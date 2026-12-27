"""Project checked list operations without treating model prose as action history."""
# ruff: noqa: RUF001
import re

from ecommerce_agent.agent.runtime.subject_spans import inside_product_name, product_alias_indices
from ecommerce_agent.presentation.task_models import RecommendationOperation, TaskOutcome


def verified_operation(previous: TaskOutcome) -> RecommendationOperation | None:
    return previous.verified_operation()


def arrangement_overview(operation: RecommendationOperation | None) -> str:
    if operation is None:
        return ('现有记录只保存这份清单及逐件依据，没有保存可核验的局部替换操作；'
                '不能还原换入或保留位置的历史，也不能把编号当成综合优劣排名。')
    retained = '、'.join(f'第{index + 1}件' for index in range(len(operation.after_product_ids))
                        if index + 1 != operation.target_position)
    keep = f'，保留{retained}的原商品与位置' if retained else ''
    return (f'这次只替换第{operation.target_position}件{keep}。'
            '换入商品位于指定替补位置，其余位置延续原清单；'
            '这说明本次安排的来源，不能据此认定为综合优劣排名。')


def operation_claim_text(
    text: str, operation: RecommendationOperation | None, names: tuple[str, ...],
) -> str:
    """Remove only proven positional clauses from the claim-checking view, not the answer."""
    if operation is None:
        return text
    from ecommerce_agent.agent.runtime.interaction import ordinal_index

    ordinal = r'第\s*([零一二三四五六七八九十两0-9]+)\s*[款件项个]'
    # Normalize compact lists in the validation view only, preserving public prose.
    text = re.sub(r'第([一二三四五六七八九十两0-9]+)[、和与及]'
                  r'([一二三四五六七八九十两0-9]+)件', r'第\1件和第\2件', text)
    positions = r'(?:' + ordinal + r')(?:\s*[、和与及]\s*(?:' + ordinal + r'))*'
    patterns = (
        (r'(?P<positions>' + positions + r')(?:全部|都)?(?:保留|沿用|照旧|保持不变)'
         r'(?:在)?(?:原来?的?)?(?:位置|原位)?', False),
        (r'(?:保留|沿用)(?P<positions>' + positions + r')', False),
        (r'(?:只|仅)?(?:替换|换掉|更换)(?P<positions>' + positions + r')', True),
        (r'(?:只|仅)换(?P<positions>' + positions + r')', True),
        (r'(?:已确认|已核实|已核验)的替换只(?:改了|改动了)'
         r'(?P<positions>' + positions + r')', True),
        (r'(?P<positions>' + positions + r')的身份(?:与|和)位置(?:都|均)?保留', False),
        (r'(?P<positions>' + positions + r')(?:的商品)?(?:已经|已)?'
         r'(?:换好|换成|更换为|替换为)', True),
    )
    for pattern, replaced in patterns:
        def project(match: re.Match[str], *, is_target: bool = replaced,
                    original: str = text) -> str:
            if inside_product_name(original, match.start(), match.end(), names):
                return match.group()
            prefix = re.split(r'[，。；:：,;！？!?\n]', original[:match.start()])[-1]
            if re.search(r'不|未|无|没|并非|取消|撤销|放弃', prefix):
                return match.group()
            indices = {ordinal_index(raw.replace('两', '二'))
                       for raw in re.findall(ordinal, match.group('positions'))}
            target = operation.target_position - 1
            valid = (indices == {target} if is_target else
                     bool(indices) and all(i is not None and i < len(names) and i != target
                                           for i in indices))
            return '已核验的位置操作' if valid else match.group()

        text = re.sub(pattern, project, text)
    # This bounded local statement follows from one checked replacement, and
    # says nothing about exclusive suitability across the product directory.
    def local_unique(match: re.Match[str]) -> str:
        prefix = re.split(r'[，。；,;！？!?\n]', text[:match.start()])[-1]
        indices = {ordinal_index(raw.replace('两', '二')) for raw in re.findall(ordinal, prefix)}
        # Require an explicit, resolved subject. A category short name is an
        # identity reference too, not permission to erase a claim about any item.
        subject = re.sub(ordinal, '', prefix).strip()
        subject = re.sub(r'(?:就是|属于|是|为)\s*$', '', subject).strip(' *“”「」"')
        mentioned = product_alias_indices(subject, names) if subject else set()
        target = operation.target_position - 1
        if ((not indices and not mentioned) or (subject and mentioned != {target})
                or (indices and indices != {target})):
            return match.group()
        return '本次已核验的换入方向'

    text = re.sub(r'本次唯一换入的方向', local_unique, text)
    return text


def unsupported_ranking_claim(text: str, names: tuple[str, ...] = ()) -> bool:
    """A display order and product facts never establish subjective scores/rankings."""
    # A numeric point value is itself a scoring claim, regardless of the verb or
    # label used to introduce it. Minutes, decibels and fractions are other units.
    for score in re.finditer(r'(?<![\d.])\d+(?:\.\d+)?\s*分(?=$|[、，。；,.!?！？;\s]|的)', text):
        if not inside_product_name(text, score.start(), score.end(), names):
            return True
    for clause in re.split(r'[，。；,;！？!?\n]|但是|不过|但|却', text):
        for match in re.finditer(r'评分|得分|分数|打分|排名|排行|综合(?:优劣)?排序', clause):
            if inside_product_name(clause, match.start(), match.end(), names):
                continue
            prefix, suffix = clause[:match.start()], clause[match.end():]
            denied = re.search(
                r'(?:没有|尚无|未(?:记录|保存|提供|进行|做|作|按)|并非|不能|无法|'
                r'不代表|不表示|不等于|不是)'
                r'[^，。；]{0,28}$', prefix,
            )
            unknown = re.match(r'(?:的)?(?:依据|来源|记录|信息|资料)?'
                               r'(?:尚未提供|没有保存|未保存|未知|不详|不足)', suffix)
            if not denied and not unknown:
                return True
    return False
