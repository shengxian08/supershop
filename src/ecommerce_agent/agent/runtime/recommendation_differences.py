"""Bind numeric differences to the actual ordered recommendation identities."""
# ruff: noqa: RUF001
import re
from dataclasses import dataclass

from ecommerce_agent.agent.runtime.comparison_differences import strip_verified_differences
from ecommerce_agent.agent.runtime.subject_spans import inside_product_name

_UNIT = r"人民币|美元|欧元|小时|元|块|克|kg|g\b|h\b"
_LABEL = r"价格|单价|售价|重量|续航"
_RELATIVE = ("当前这款", "这款", "本款", "该款", "前一款", "上一款", "后一款", "下一款", "另一款")


@dataclass(frozen=True, slots=True)
class VerifiedRecommendationText:
    text: str
    operands: tuple[tuple[int, str], ...] = ()


def verified_recommendation_text(
    text: str, subjects: list[dict[str, object]], index: int,
) -> VerifiedRecommendationText | None:
    """Remove only proven numeric spans from the claim-checking view, never the reason."""
    if not re.search(r"(?<!对)比(?!较|对)|相差|差价|价差", text):
        return VerifiedRecommendationText(text)
    names = tuple(str(subject.get("name", "")) for subject in subjects)
    if not 0 <= index < len(subjects) or not all(names) or len(set(names)) != len(names):
        return None
    references = "|".join(re.escape(name) for name in sorted((*names, *_RELATIVE),
                                                             key=len, reverse=True))
    pattern = re.compile(
        r"(?:(?P<left>" + references + r")(?:的)?(?P<label>" + _LABEL + r")?"
        r"|(?P<label_only>" + _LABEL + r"))?比(?P<right>" + references + r")"
        r"(?:的)?(?P<right_label>" + _LABEL + r")?"
        r"(?P<direction>便宜|高|低|贵|重|轻|多|少|长|短)\s*(?:约\s*)?"
        r"(?P<amount>\d+(?:\.\d+)?)\s*(?P<unit>" + _UNIT + r")", re.I,
    )

    def resolve(reference: str | None) -> int | None:
        if reference is None or reference in {"当前这款", "这款", "本款", "该款"}:
            return index
        if reference in names:
            return names.index(reference)
        if reference in {"前一款", "上一款"}:
            return index - 1 if index else None
        if reference in {"后一款", "下一款"}:
            return index + 1 if index + 1 < len(subjects) else None
        if reference == "另一款" and len(subjects) == 2:
            return 1 - index
        return None

    checked = text
    operands: set[tuple[int, str]] = set()
    for match in reversed(list(pattern.finditer(text))):
        left, right = resolve(match.group("left")), resolve(match.group("right"))
        if left is None or right is None or left == right:
            return None
        prefix = re.split(r"[，。；,;！？!?\n]", text[:match.start()])[-1]
        if (re.search(r"不|并非|不是|没有|未必|全网|全球|全世界|市场", prefix[-20:])
                or (match.group("left") is None and any(
                    name in prefix and other != index for other, name in enumerate(names)
                ))
                or re.match(r"\s*(?:[（(\[]\s*)?(?:约\s*)?(?:[/／]|每|per\b)",
                            text[match.end():], re.I)):
            return None
        unit = match.group("unit").lower()
        field = ("price_minor" if unit in {"元", "块", "人民币", "美元", "欧元"} else
                 "specifications.battery_hours" if unit in {"小时", "h"} else
                 "specifications.weight_g")
        pair = [subjects[left], subjects[right]]
        if any(type(subject.get(field)) is not int for subject in pair):
            return None
        if field.startswith("specifications.") and any(
            not isinstance(subject.get("specifications.source"), str)
            or not str(subject["specifications.source"]).strip() for subject in pair
        ):
            return None
        label = match.group("label") or match.group("label_only") or ""
        right_label = match.group("right_label") or ""
        canonical = (names[left] + label + "比" + names[right] + right_label
                     + match.group("direction") + match.group("amount") + unit)
        if strip_verified_differences(canonical, pair) is None:
            return None
        operands.update(((left, field), (right, field)))
        checked = checked[:match.start()] + checked[match.end():]
    # Unbound objects, unknown units, and unhandled comparison forms retain no exemption.
    if re.search(r"(?:相差|差价|价差|(?<!对)比(?!较|对))[^，。；,;！？!?\n]{0,70}\d", checked):
        return None
    if operands:
        # A validated pair span cannot turn an adjacent other-product assertion
        # into an absolute property of this recommendation's current subject.
        for other, name in enumerate(names):
            if other == index:
                continue
            alias = name.removesuffix("（合成样品）")
            if alias and any(
                not inside_product_name(checked, match.start(), match.end(), (names[index],))
                for match in re.finditer(re.escape(alias), checked)
            ):
                return None
        for reference in _RELATIVE:
            if resolve(reference) == index:
                continue
            if any(not inside_product_name(checked, match.start(), match.end(), (names[index],))
                   for match in re.finditer(re.escape(reference), checked)):
                return None
        from ecommerce_agent.agent.runtime.interaction import ordinal_index

        for match in re.finditer(r"第\s*([一二三四五六七八九十两0-9]+)\s*[款件个]", checked):
            if (not inside_product_name(checked, match.start(), match.end(), (names[index],))
                    and ordinal_index(match.group(1)) != index):
                return None
    return VerifiedRecommendationText(checked, tuple(sorted(operands)))
