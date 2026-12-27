"""Reject an unrequested purpose switch without turning soft purposes into filters."""
# ruff: noqa: RUF001
import re

_PURPOSE_WORDS = {
    'office': ('办公', '桌面', '桌前', '打字', '书写', '文档', 'office', 'desktop'),
    'commute': ('通勤', '上下班', '地铁', '公交', 'commute', 'commuting'),
    'sport': ('运动', '跑步', '健身', '锻炼', 'sport', 'workout', 'fitness'),
    'travel': ('旅行', '出行', '旅途', 'travel'),
    'home': ('居家', '家中', '家用', '家里', 'home'),
    'gaming': ('游戏', '电竞', 'gaming'),
}
_NEGATED_PREFIX = re.compile(
    r'(?:未(?:标注|提供|说明|提及|列明|明确)|没有(?:标注|提供|说明|提及)?|'
    r'不(?:清楚|确定|明确)|无法(?:判断|确认|确定)|'
    r'不是|并非|不(?:适合|用于|考虑|需要|要)|不要|无需|排除)'
    r'(?:其|该|此|任何)?(?:是否|能否)?(?:适合|适用于|用于|用来|面向|支持|的)?\s*$'
)
_UNKNOWN_SUFFIX = re.compile(
    r'(?:用途|场景|方面|需求|适用性|适用情况|适用程度|适合程度)?'
    r'(?:(?:尚未|未)(?:标注|提供|说明|明确)|'
    r'(?:尚)?(?:未知|不详|不明确|不确定)|(?:无法|不能)(?:判断|确认|确定))'
)


def _positive_purposes(text: str) -> set[str]:
    result: set[str] = set()
    for clause in re.split(r'[，。；,;！？!?\n]', text):
        for purpose, words in _PURPOSE_WORDS.items():
            for word in words:
                pattern = (r'(?<![a-z])' + word + r'(?![a-z])'
                           if word.isascii() else re.escape(word))
                for match in re.finditer(pattern, clause, re.I):
                    if (not _NEGATED_PREFIX.search(clause[:match.start()])
                            and not _UNKNOWN_SUFFIX.match(clause[match.end():])):
                        result.add(purpose)
    return result


def unrequested_purpose_switch(
    reason: str, current_purpose: object, current_message: str,
) -> bool:
    """A negative purpose mention cannot justify positive advice for another need."""
    if not isinstance(current_purpose, str) or current_purpose not in _PURPOSE_WORDS:
        return False
    described = _positive_purposes(reason)
    return bool(described and current_purpose not in described
                and not described.intersection(_positive_purposes(current_message)))
