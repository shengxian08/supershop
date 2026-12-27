"""Check a local replacement's old/new identity without granting old fact authority."""
# ruff: noqa: RUF001
import re
from collections.abc import Mapping
from uuid import UUID

from ecommerce_agent.agent.models.dialogue import (
    Recommendation,
    RevisionPlan,
    replacement_reference,
)
from ecommerce_agent.agent.runtime.subject_spans import inside_product_name
from ecommerce_agent.presentation.task_models import TaskOutcome


def replacement_claim_text(
    text: str, *, previous: TaskOutcome | None, previous_names: tuple[str, ...],
    recommendations: tuple[Recommendation, ...], names: Mapping[str, str],
    message: str, categories: tuple[str, ...], subject_id: UUID | None = None,
    description: str | None = None,
    revision: RevisionPlan | None = None,
) -> str | None:
    if previous is None or len(previous_names) != len(previous.recommendations):
        return text
    original = tuple(item.product_id for item in previous.recommendations)
    replacing, index = (revision.replacement if revision is not None
                        else replacement_reference(message, len(original)))
    revised = tuple(item.product_id for item in recommendations)
    if (not replacing or index is None or index >= len(revised)
            or len(revised) != len(original) or revised[index] in original
            or any(revised[i] != identity for i, identity in enumerate(original) if i != index)):
        return text
    if subject_id is not None and subject_id != revised[index]:
        return text
    old_name, new_name = previous_names[index], names.get(str(revised[index]))
    if not old_name or not new_name or previous_names.count(old_name) != 1:
        return text
    aliases = [old_name, *(word for word in categories if word in old_name
                          and sum(word in name for name in previous_names) == 1)]
    if subject_id is not None and description is not None:
        for fact in previous.facts:
            if (fact.product_id != original[index] or fact.path.split('.')[-1] != 'description'
                    or not isinstance(fact.value, str)):
                continue
            old_description = fact.value.strip('。.!！?？；; \n')
            if (old_description and old_description not in description and re.search(
                r'(?:公开|商品)?(?:介绍|描述|说明).{0,8}' + re.escape(old_description), text,
            )):
                return None
    known_old_aliases = [
        *(name for name in previous_names if previous_names.count(name) == 1),
        *(word for word in categories if sum(word in name for name in previous_names) == 1),
    ]
    old = '(?:' + '|'.join(re.escape(word)
                          for word in sorted(set(known_old_aliases), key=len, reverse=True)) + ')'
    patterns = [re.compile(
        r'(?P<old>' + old + r')(?P<swap>换成|替换为|改为)(?:商品)?[「“\"\x27]?'
        + re.escape(new_name) + r'[」”\"\x27]?(?=$|[，。；：,;:！？!?\s])'
    )]
    if subject_id is not None:
        patterns.append(re.compile(
            r'(?:替代|代替|替换|换掉)(?:原来?的?)?[「“\"\x27]?(?P<old>' + old
            + r')[」”\"\x27]?(?=$|[，。；：,;:！？!?\s])'
        ))
    all_names = (*previous_names, *names.values())
    invalid = False
    for pattern in patterns:
        def project(match: re.Match[str], original_text: str = text) -> str:
            nonlocal invalid
            if inside_product_name(original_text, match.start(), match.end(), all_names):
                return match.group()
            if match.group('old') not in aliases:
                invalid = True
                return match.group()
            prefix = re.split(r'[，。；,;！？!?、\n]', original_text[:match.start()])[-1]
            if re.search(r'[不未无没非否]|取消|撤销|停止|放弃|忽略', prefix):
                invalid = True
                return match.group()
            start, end = match.span('old')
            return original_text[match.start():start] + '原选项' + original_text[end:match.end()]

        text = pattern.sub(project, text)
    return None if invalid else text
