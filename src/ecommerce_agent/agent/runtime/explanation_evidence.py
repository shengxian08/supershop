"""Pure binding of explanation targets and before/after evidence views."""
# ruff: noqa: RUF001
import re
from collections.abc import Mapping

from ecommerce_agent.agent.models.dialogue import Recommendation
from ecommerce_agent.presentation.task_models import RecommendationOperation


def explanation_indices(
    proposed: tuple[Recommendation, ...], previous: tuple[Recommendation, ...],
) -> list[int] | None:
    """Structured identities determine scope; presentation positions determine numbering."""
    positions = {item.product_id: index for index, item in enumerate(previous)}
    ids = tuple(item.product_id for item in proposed)
    if (not ids or len(ids) > 20 or len(set(ids)) != len(ids)
            or len(ids) not in {1, len(previous)}
            or any(identity not in positions for identity in ids)):
        return None
    return sorted(positions[identity] for identity in ids)


_PURPOSES = (
    (r'打字|输入|书写', r'键盘|打字|输入|书写'),
    (r'阅读|照明', r'台灯|阅读|照明'),
    (r'收纳|整理', r'收纳|整理|装下.*小物'),
    (r'补电|充电', r'充电'),
)


def _purpose_supported(text: str, subject: Mapping[str, object]) -> bool:
    public = ' '.join(str(subject.get(key, '')) for key in ('name', 'description'))
    claims = [evidence for claim, evidence in _PURPOSES if re.search(claim, text)]
    # Only this bounded purpose vocabulary can be projected away. Numbers,
    # capabilities, and unknown prose still reach the ordinary fact checker.
    rest = text
    for claim, _ in _PURPOSES:
        rest = re.sub(claim, '', rest)
    rest = re.sub(r'方向|桌面|桌边|随手|手机|小物|杂物|[、，,\s“”"「」]', '', rest)
    return bool(claims) and not rest and all(re.search(pattern, public) for pattern in claims)


def temporal_claim_view(
    text: str, operation: RecommendationOperation | None,
    subjects: list[dict[str, object]], removed: dict[str, object] | None,
) -> str | None:
    """Project only checked transitions; old assistant text never supplies before facts."""
    temporal = bool(re.search(r'(?:由|从)[^。；;\n]{1,80}(?:转为|转到|转成|变成)|'
                              r'(?:阅读|照明|收纳|补电|打字)(?:方向)?不再在这份表里', text))
    if operation is None or removed is None:
        return None if temporal else text
    from ecommerce_agent.agent.runtime.interaction import ordinal_index

    before = list(subjects)
    target = operation.target_position - 1
    before[target] = removed
    invalid = False

    def transition(match: re.Match[str]) -> str:
        nonlocal invalid
        index = ordinal_index(match.group('position').replace('两', '二'))
        if (index != target or not _purpose_supported(match.group('old'), removed)
                or not _purpose_supported(match.group('new'), subjects[target])):
            invalid = True
            return match.group()
        return '已核验的用途变化'

    text = re.sub(
        r'第(?P<position>[一二三四五六七八九十两0-9]+)件(?:的方向)?'
        r'(?:由|从)(?:原本的|原来的)?(?P<old>[^，。；,;\n]{1,40}?)(?:转为|转到|转成)'
        r'(?P<new>[^，。；,;\n]{1,40})', transition, text,
    )

    def whole_list(match: re.Match[str]) -> str:
        nonlocal invalid
        old = re.split(r'[、,，]', match.group('old'))
        new = re.split(r'[、,，]', match.group('new'))
        if (len(old) != len(before) or len(new) != len(subjects)
                or not all(_purpose_supported(claim, subject)
                           for claims, pool in ((old, before), (new, subjects))
                           for claim, subject in zip(claims, pool, strict=True))):
            invalid = True
            return match.group()
        return '已核验的整份用途变化'

    text = re.sub(r'从[“"](?P<old>[^”"]+)[”"]变成[“"](?P<new>[^”"]+)[”"]',
                  whole_list, text)

    def absent(match: re.Match[str]) -> str:
        nonlocal invalid
        purpose = match.group('purpose')
        if (not _purpose_supported(purpose, removed)
                or any(_purpose_supported(purpose, subject) for subject in subjects)):
            invalid = True
            return match.group()
        return '已核验的旧用途退出本表'

    text = re.sub(r'(?P<purpose>阅读照明|阅读|照明|收纳|补电|打字)(?:方向)?'
                  r'不再在这份表里', absent, text)
    return None if invalid else text
