"""Recognize a literal retained exclusion, without accepting a product capability claim."""
# ruff: noqa: RUF001
import re
from collections.abc import Mapping


def constraint_claim_text(text: str, constraints: Mapping[str, object]) -> str | None:
    terms = constraints.get('exclude_terms', ())
    if not isinstance(terms, (tuple, list)):
        return text
    invalid = False
    for term in terms:
        if not isinstance(term, str) or not term:
            continue
        pattern = re.compile(
            r'(?:排除|不要|不推荐)[「“\"\x27]?' + re.escape(term)
            + r'[」”\"\x27]?(?=(?:处理|的要求|的条件)?(?:$|[，。；,;！？!?、\s」”\"\x27]))'
        )

        def project(match: re.Match[str], original: str = text) -> str:
            nonlocal invalid
            prefix = re.split(r'[，。；,;！？!?、\n]', original[:match.start()])[-1]
            # Any negative scope keeps the original subject in strict claim checking.
            # This deliberately prefers a conservative fallback over interpreting
            # double negatives or an instruction to cancel a saved exclusion.
            if re.search(r'[不未无没非否]|取消|撤销|停止|放弃|忽略', prefix):
                invalid = True
                return match.group()
            return '保留该排除条件'

        text = pattern.sub(project, text)
    return None if invalid else text
