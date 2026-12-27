"""Verify explicitly named qualitative comparisons using typed current values."""

# ruff: noqa: RUF001
import re
from typing import cast

from ecommerce_agent.agent.runtime.subject_spans import inside_product_name

_METRIC = r"价格|售价|单价|重量|续航"
_PREFIX = (r"(?:本次|当前|这次)?(?:比较|对比)?(?:中|内)?"
           r"(?:(?:在)?(?P<metric>" + _METRIC + r")(?:上|方面|来看)?[：:]?)?")


def strip_verified_relations(text: str, subjects: list[dict[str, object]]) -> str | None:
    by_name = {str(s['name']): s for s in subjects}
    names = '|'.join(re.escape(n) for n in sorted(by_name, key=len, reverse=True))
    before = (r'(?P<left>' + names + r')(?:的)?(?P<label>' + _METRIC + r')?')
    after = r'(?P<right>' + names + r')'
    patterns = (
        re.compile(_PREFIX + before + r'(?P<negative>并非|不是|不)?比' + after + r'(?:的)?'
                   r'(?P<right_label>' + _METRIC + r')?'
                   r'(?P<direction>更轻|更重|更贵|更便宜|更高|更低|更长|更短)'),
        re.compile(_PREFIX + before + r'(?P<direction>高于|低于|重于|轻于|长于|短于)' + after),
    )
    clauses = re.split(r'([，。；,;！？!?\n])', text)
    for index in range(0, len(clauses), 2):
        clause = clauses[index].strip()
        triggers = re.finditer(
            r'(?<!对)比(?!较|对).{0,100}(?:更轻|更重|更贵|更便宜|更高|更低|更长|更短)'
            r'|高于|低于|重于|轻于|长于|短于', clause,
        )
        if not any(not inside_product_name(clause,m.start(),m.end(),tuple(by_name))
                   for m in triggers):
            continue
        match = next((m for p in patterns if (m := p.fullmatch(clause)) is not None), None)
        if match is None:
            return None
        left, right = by_name[match['left']], by_name[match['right']]
        direction = match['direction']
        field, labels = (
            ('specifications.weight_g', {'重量'}) if re.search(r'轻|重', direction) else
            ('specifications.battery_hours', {'续航'}) if re.search(r'长|短', direction) else
            ('price_minor', {'价格', '售价', '单价'})
        )
        if left is right or any(
            label and label not in labels for label in
            (match['metric'], match['label'], match.groupdict().get('right_label'))
        ):
            return None
        values = [s.get(field) for s in (left, right)]
        if any(type(v) is not int or v < 0 for v in values):
            return None
        if field == 'price_minor' and (
            left.get('currency') != right.get('currency')
            or not re.fullmatch(r'[A-Z]{3}', str(left.get('currency')))
        ):
            return None
        high = bool(re.search(r'重|贵|高|长', direction))
        a, b = cast(int, values[0]), cast(int, values[1])
        relation = a > b if high else a < b
        if relation is bool(match.groupdict().get('negative')):
            return None
        # Identity has been checked before this transformation; retain the
        # subject for subsequent local claims without treating its name as one.
        clauses[index] = str(left['name'])
    return ''.join(clauses)
