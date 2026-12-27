"""Keep a published numeric specification distinct from unknown experience or measurement."""
# ruff: noqa: RUF001
import re
from collections.abc import Mapping

_MISSING = re.compile(
    r'未知|不详|(?:尚|暂)?未(?:公开|提供|说明|标注)|没有(?:公开|提供|说明|标注)|'
    r'(?:仍|尚|暂|均|都)?无(?:公开|明确|相关)?(?:资料|说明|信息|数据|参数)|'
    r'缺少(?:公开|明确|相关)?(?:资料|说明|信息|数据|参数)'
)
_MEASUREMENT_PREFIX = re.compile(
    r'(?:实测|实称|实际|测量|称重|检测|评测|测评)(?:的)?\s*[:：]?\s*$'
)
_OTHER_OBJECT_SUFFIX = re.compile(
    r'^(?:资料|信息|数据)?(?:的|相关|具体)?(?:实际)?(?:实测|实称|测量|称重|检测|认证|评测|测评|测试)'
    r'(?:方法|条件|标准|过程|报告|结果|数据|值)|'
    r'^(?:的)?(?:准确性|真实性|影响|是否|能否)|'
    r'^(?:对|与|和).*(?:影响|关系)'
)
_DENIED_MISSING = re.compile(r'并非|不是|不代表|不意味着|不能说|不应说|不再|并不能认定')
_PERSONAL_OBJECT_PREFIX = re.compile(
    r'(?:我|你|您)(?:的)?(?:行李|背包|手机|电脑|笔记本|设备|身体|体重)'
    r'(?:的)?(?:总)?\s*[:：]?\s*$'
)


def known_numeric_absence(text: str, subject: Mapping[str, object]) -> tuple[str, ...]:
    missing = set()
    name = str(subject.get('name', ''))
    for clause in re.split(r'[，,。；;！？!?\n]|但是|不过|但|而是', text):
        clause = clause.replace(name, '') if name else clause
        for label, field, unit in (
            ('重量', 'specifications.weight_g', '克'),
            ('续航', 'specifications.battery_hours', '小时'),
        ):
            value = subject.get(field)
            if type(value) is not int or label not in clause:
                continue
            # A stated quantity may coexist with unknown subjective experience.
            stated = re.compile(
                re.escape(label) + r'(?:的)?(?:公开|标称|标注)?(?:为|是|约)?\s*'
                r'\d+(?:\.\d+)?\s*(?:克|kg|g|千克|小时|h)'
            )
            remaining = stated.sub('已给出的数值', clause)
            if label not in remaining:
                continue
            for absence in _MISSING.finditer(remaining):
                if _DENIED_MISSING.search(remaining[:absence.start()]):
                    continue
                for term in re.finditer(label, remaining):
                    if abs(term.start() - absence.start()) > 64:
                        continue
                    prefix = remaining[:term.start()]
                    suffix = _MISSING.sub('', remaining[term.end():], count=1)
                    # Modifiers belong to this numeric term, not every term in
                    # a coordinated assertion such as "mass and actual comfort".
                    if (_MEASUREMENT_PREFIX.search(prefix)
                            or _PERSONAL_OBJECT_PREFIX.search(prefix)
                            or _OTHER_OBJECT_SUFFIX.search(suffix)):
                        continue
                    missing.add(f'{label}{value}{unit}')
    return tuple(sorted(missing))
