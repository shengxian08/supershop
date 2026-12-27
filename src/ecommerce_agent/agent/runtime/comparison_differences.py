"""Validate pairwise arithmetic before other comparison prose checks."""

# ruff: noqa: RUF001
import re
from collections.abc import Mapping
from decimal import Decimal

_UNIT = r"元|块|人民币|美元|欧元|小时|克|kg|g\b|h\b"
_NUMBER = r"(?P<amount>\d+(?:\.\d+)?)\s*(?P<unit>" + _UNIT + r")"
_LABEL = r"价格|单价|售价|重量|续航"


def _current_pair_scope(prefix: str, names: tuple[str, ...]) -> bool:
    scope = re.sub(r"[\s*_'\"‘’“”【】「」]", "", prefix)
    for index, name in enumerate(names):
        scope = scope.replace(name, f"#{index}#")
    if re.fullmatch(r"(?:#0#[与和及、]#1#|#1#[与和及、]#0#)(?:的)?", scope):
        return True
    return re.fullmatch(
        r"(?:(?:本次|当前|这次)(?:比较|对比)?(?:集合)?(?:中|内)?)?"
        r"(?:这)?(?:两者|二者|两款|两件)?(?:的)?", scope,
    ) is not None


def strip_verified_differences(
    text: str, subjects: list[dict[str, object]], *, aliases: Mapping[str, str] | None = None,
) -> str | None:
    if len(subjects) != 2:
        unsupported = re.search(r"相差|差价|价差|(?<!对)比(?!较|对)[^，。；,;]{0,40}\d", text)
        return None if unsupported else text
    canonical_names = tuple(str(s["name"]) for s in subjects)
    by_name = {str(s["name"]): s for s in subjects}
    for alias, canonical in (aliases or {}).items():
        if canonical in by_name and alias not in by_name:
            by_name[alias] = by_name[canonical]
    canonical_pattern = "|".join(re.escape(name) for name in canonical_names)
    names = "|".join(re.escape(name) for name in sorted(by_name, key=len, reverse=True))
    # A neutral heading followed by an explicitly named unit-price statement
    # makes no numeric difference claim. Never strip a heading before a bare
    # amount, a third product, or an actual quantified difference.
    text = re.sub(
        r"(?:差价|价差)(?:与|和)(?:取向|用途|定位)(?:清晰|如下|比较|对比)[：:]"
        r"(?=\s*[*_]*(?:" + canonical_pattern + r")[*_]*\s*(?:公开价|售价|单价|价格)"
        r"(?:为|是)?\s*\d+(?:\.\d+)?\s*(?:人民币|元|块)"
        r"(?!\s*(?:[/／]|每|per\b)))", "", text,
    )
    named = re.compile(
        r"(?P<left>" + names + r")(?:的)?(?P<label>" + _LABEL + r")?比"
        r"(?P<right>" + names + r")(?:的)?(?P<right_label>" + _LABEL + r")?"
        r"(?P<direction>高|低|贵|便宜|重|轻|多|少|长|短)\s*" + _NUMBER,
        re.I,
    )
    absolute = re.compile(
        r"(?P<label>" + _LABEL + r")?(?P<operator>相差|(?:差价|价差)(?:为|是)?)\s*"
        + _NUMBER, re.I,
    )
    for pattern in (named, absolute):
        for match in reversed(list(pattern.finditer(text))):
            unit = match.group("unit").lower()
            field, factor, labels = (
                ("price_minor", 100, {"价格", "单价", "售价"})
                if unit in {"元", "块", "人民币", "美元", "欧元"} else
                ("specifications.battery_hours", 1, {"续航"}) if unit in {"小时", "h"} else
                ("specifications.weight_g", 1000 if unit == "kg" else 1, {"重量"})
            )
            prefix = re.split(r"[，。；,;！？!?\n]", text[:match.start()])[-1]
            if ((match.group("label") and match.group("label") not in labels)
                    or (match.groupdict().get("right_label")
                        and match.groupdict()["right_label"] not in labels)
                    or re.search(r"不|并非|不是|没有|未必|全网|全球|全世界|市场", prefix[-20:])):
                return None
            values = [s.get(field) for s in subjects]
            if any(type(value) is not int for value in values):
                return None
            if re.match(r"\s*(?:[（(\[]\s*)?(?:约\s*)?(?:[/／]|每|per\b)",
                        text[match.end():], re.I):
                return None
            if field == "price_minor":
                currency = {"美元": "USD", "欧元": "EUR"}.get(unit, "CNY")
                if any(s.get("currency") != currency for s in subjects):
                    return None
            delta = Decimal(match.group("amount")) * factor
            replacement = ""
            if pattern is named:
                scope = re.sub(r"[\s*_'\"‘’“”【】「」]", "", prefix)
                scoped = re.fullmatch(
                    r"(?:本次|当前|这次)?(?:比较|对比)?(?:中|内)?"
                    r"(?:(?:在)?(?P<metric>价格|售价|单价|重量|续航)(?:上|方面|来看)?[：:]?)?",
                    scope,
                )
                if scoped is None or (
                    scoped.group("metric") and scoped.group("metric") not in labels
                ):
                    return None
                left, right = by_name[match.group("left")], by_name[match.group("right")]
                direction = match.group("direction")
                high = direction in {"高", "贵", "重", "多", "长"}
                compatible = ({"高", "低", "贵", "便宜"} if field == "price_minor" else
                              {"重", "轻"} if field.endswith("weight_g") else
                              {"多", "少", "长", "短"})
                if (left is right or direction not in compatible or delta <= 0
                        or Decimal(str(left[field])) - Decimal(str(right[field]))
                        != (delta if high else -delta)):
                    return None
                replacement = str(left["name"]) + "与" + str(right["name"])
            else:
                if (not _current_pair_scope(prefix, canonical_names)
                        or (match.group("operator").startswith(("差价", "价差"))
                            and field != "price_minor")
                        or abs(Decimal(str(values[0])) - Decimal(str(values[1]))) != delta):
                    return None
            text = text[:match.start()] + replacement + text[match.end():]
    # A numeric comparison with an unrecognized subject/unit/predicate is not a price fact.
    if re.search(r"(?:相差|差价|价差|(?<!对)比(?!较|对))[^，。；,;！？!?\n]{0,70}\d", text):
        return None
    return text
