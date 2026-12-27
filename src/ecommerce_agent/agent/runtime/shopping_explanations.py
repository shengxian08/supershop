"""Bind natural explanations to the already displayed historical identities."""
# ruff: noqa: RUF001
import re

from ecommerce_agent.agent.models.dialogue import Recommendation
from ecommerce_agent.agent.runtime.subject_spans import inside_product_name


def ordered_explanations(
    proposed: tuple[Recommendation, ...], previous: tuple[Recommendation, ...], indices: list[int],
) -> tuple[Recommendation, ...] | None:
    expected = tuple(previous[index] for index in indices)
    by_id = {item.product_id: item for item in proposed}
    if len(by_id) != len(proposed) or set(by_id) != {item.product_id for item in expected}:
        return None
    ordered = []
    for old in expected:
        item = by_id[old.product_id]
        allowed = {(ref.tool_call_id, ref.path.removeprefix('output.')) for ref in old.fact_refs}
        if any((ref.tool_call_id, ref.path.removeprefix('output.')) not in allowed
               for ref in item.fact_refs):
            return None
        # A rewritten explanation cannot shrink the persisted proof of the
        # original selection. Validate the model's references above, then retain
        # the historical evidence tuple alongside its new, verified reason.
        ordered.append(item.model_copy(update={'fact_refs': old.fact_refs}))
    return tuple(ordered)


def _position_names_match(
    clause: str, ordinal: str, names: tuple[str, ...], categories: tuple[str, ...],
) -> bool:
    from ecommerce_agent.agent.runtime.interaction import ordinal_index

    references = [(match.start(), ordinal_index(match.group(1).replace('两', '二')))
                  for match in re.finditer(ordinal, clause)
                  if not inside_product_name(clause, match.start(), match.end(), names)]
    if not references:
        return True
    aliases: dict[str, set[int]] = {}
    for index, name in enumerate(names):
        if name:
            aliases.setdefault(name, set()).add(index)
    for category in categories:
        matching = {i for i, name in enumerate(names) if category and category in name}
        if len(matching) == 1:
            aliases.setdefault(category, set()).update(matching)
    spans = [(match.start(), match.end(), identities)
             for alias, identities in aliases.items()
             for match in re.finditer(re.escape(alias), clause)]
    # Prefer a complete name to its nested category alias; count each mention once.
    labels: list[tuple[int, int, set[int]]] = []
    for span in sorted(spans, key=lambda entry: (entry[0], -entry[1])):
        if not labels or span[0] >= labels[-1][1]:
            labels.append(span)
    if not labels:
        return True  # Multiple positions may discuss purposes without naming identities.
    if len(references) == 1:
        return all(identities == {references[0][1]} for _, _, identities in labels)
    if len(references) != len(labels):
        return False
    events = sorted([(start, 'position') for start, _ in references]
                    + [(start, 'name') for start, _, _ in labels])
    sequence = [kind for _, kind in events]
    count = len(references)
    grouped = sequence in (['position'] * count + ['name'] * count,
                          ['name'] * count + ['position'] * count)
    paired = sequence in (['position', 'name'] * count, ['name', 'position'] * count)
    if (grouped and not re.search(r'分别|依次|对应', clause)) or not (grouped or paired):
        return False
    return all(identities == {reference[1]}
               for reference, (_, _, identities) in zip(references, labels, strict=True))


def explanation_overview(
    content: str, names: tuple[str, ...], categories: tuple[str, ...],
    *, ordered_choices_verified: bool = False,
) -> str | None:
    from ecommerce_agent.agent.runtime.interaction import ordinal_index

    text = content.strip()
    mentioned = {
        index for index, name in enumerate(names)
        if (name and name in text) or any(word in text and word in name for word in categories)
    }
    ordinal = r'第\s*([零一二三四五六七八九十两0-9]+)\s*[款件个项]'
    references = re.findall(ordinal, text)
    index = ordinal_index(references[0].replace('两', '二')) if len(references) == 1 else None
    unconfirmed_status = (index is not None and index < len(names)
        and (not mentioned or mentioned == {index}) and re.search(
        ordinal + r'(?:的)?(?:替换|更换|调整|更新)(?:仍|尚|还|暂)?'
        r'(?:没有|未|没|无)(?:得到|获得)?(?:确认|完成|成功|结果)', text,
    ))
    if (not text or len(text) > 1000
            or (not ordered_choices_verified and (len(mentioned) > 1
                or (references and not unconfirmed_status)))
            or any((position := ordinal_index(raw.replace('两', '二'))) is None
                   or position < 0 or position >= len(names) for raw in references)
            or re.search(r'(?:先|再|首先|然后|接着|接下来|优先)\s*'
                         r'(?:解释|说明|介绍)\s*' + ordinal, text)
            or re.search(r'(?:^|\n)\s*\d+[.、)]', text)):
        return None
    if unconfirmed_status:
        # Only this verified status reference receives the ordinal exception.
        # Other prose cannot inherit permission to reorder or replace the list.
        return unconfirmed_status.group() + '。'
    # Current positions may explain different purposes. They may not rename the
    # item at a position, even when the structured recommendations are correct.
    for clause in re.split(r'[，。；,;！？!?\n]', text):
        if not _position_names_match(clause, ordinal, names, categories):
            return None
    return text


def explanation_claim_text(reason: str, index: int, names: tuple[str, ...]) -> str | None:
    from ecommerce_agent.agent.runtime.interaction import ordinal_index

    for other_index, name in enumerate(names):
        if other_index == index or name == names[index]:
            continue
        alias = name.replace('（合成样品）', '')
        if alias and any(
            not inside_product_name(reason, match.start(), match.end(), (names[index],))
            for match in re.finditer(re.escape(alias), reason)
        ):
            return None
    invalid = False

    def project(match: re.Match[str]) -> str:
        nonlocal invalid
        if inside_product_name(reason, match.start(), match.end(), names):
            return match.group()
        if ordinal_index(match.group(1).replace('两', '二')) != index:
            invalid = True
            return match.group()
        # The claim checker receives only this verified historical product.
        # Preserve the original public ordinal; reindex only the validation view.
        return '第一款'

    checked = re.sub(r'第\s*([一二三四五六七八九十两0-9]+)\s*(?:款|件|个)', project, reason)
    return None if invalid else checked
