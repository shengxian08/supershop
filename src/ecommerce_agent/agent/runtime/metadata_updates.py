"""Omit only an unmentioned, already-soft purpose echo; hard changes stay strict."""
import re
from collections.abc import Mapping

from ecommerce_agent.agent.models.dialogue import DialogueMetadata

_PURPOSE_SCOPE = re.compile(
    r'办公|工位|公司|文档|工作|上班|职场|通勤|上下班|地铁|公交|运动|跑步|健身|锻炼|'
    r'旅行|旅途|出游|出差|度假|郊游|家用|家里|居家|家中|游戏|电竞|'
    r'用途|场景|用于|用来|改成|改为|必须|要求|需要|明确|标注|硬条件|硬要求|务必|得能|'
    r'\b(?:office|work|workplace|commute|commuting|sport|travel|home|gaming|must|required)\b',
    re.I,
)


def discard_retained_updates(
    metadata: DialogueMetadata, constraints: Mapping[str, object],
    preference_fields: set[str], current_message: str,
) -> DialogueMetadata:
    key = 'preferred_use_case'
    value = metadata.updates.get(key)
    if ('use_case' not in preference_fields or 'use_case' in metadata.updates
            or {'use_case', key}.intersection(metadata.remove_items)
            or type(value) is not str or value != constraints.get('use_case')
            or not ((set(metadata.updates) - {key}) or metadata.remove_items)
            or _PURPOSE_SCOPE.search(current_message)):
        return metadata
    return metadata.model_copy(update={
        'updates': {name: item for name, item in metadata.updates.items() if name != key},
        'evidence': {name: quote for name, quote in metadata.evidence.items() if name != key},
    })
