"""Retain V2 comparison prose only after current product and fact verification."""

# ruff: noqa: RUF001
import json
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Literal, cast

from pydantic import Field, JsonValue, ValidationError, model_validator

from ecommerce_agent.agent.models.comparisons import ComparisonExplanation
from ecommerce_agent.agent.runtime.comparison_differences import strip_verified_differences
from ecommerce_agent.agent.runtime.comparison_relations import strip_verified_relations
from ecommerce_agent.agent.runtime.known_spec_absence import known_numeric_absence
from ecommerce_agent.agent.runtime.quantified_effects import (
    omit_unsupported_effects,
    unsupported_effects,
)
from ecommerce_agent.agent.runtime.shopping_answers import (
    _CLAUSE_BREAK,
    _MISSING_MEASUREMENTS,
    ShoppingEnvelope,
    _mentioned_subjects,
    _missing_public_labels,
    _money_supported,
    _positive_support,
    _subject_aliases,
    _unsupported_capability_use,
    _unsupported_text,
    normalized_shopping_json,
)
from ecommerce_agent.agent.runtime.structured_comparisons import (
    ComparisonValidationError,
    render_structured_comparison,
)
from ecommerce_agent.agent.runtime.subject_spans import inside_product_name
from ecommerce_agent.agent.runtime.task_results import _fact_entity, verify_task_answer
from ecommerce_agent.presentation.dialogue_answers import (
    _eligible,
    _products,
    observed_product_facts,
)
from ecommerce_agent.presentation.models import MAX_PRESENTATION_BYTES
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolExecutionResult, ToolSuccess

_MODIFIERS = r"(?:(?:也|反而|却|则|还|要|相对|明显|并不|并非|不是|不|未必))*"


class ShoppingComparisonEnvelope(ShoppingEnvelope):
    content: Literal['比较说明'] = Field(description=
        'This title is fixed. All model-authored purpose reasons belong under comparison.groups; '
        'numeric pair selection belongs in differences and missing fields in unknowns.')
    comparison: ComparisonExplanation | None

    @model_validator(mode='after')
    def answer_has_explanation(self) -> 'ShoppingComparisonEnvelope':
        if self.outcome == 'answer' and self.comparison is None:
            raise ValueError('An answer requires a structured comparison explanation')
        return self


_COMPARISON_SCHEMA_FIELDS = frozenset({
    'outcome', 'content', 'facts', 'tool_call_id', 'path', 'value', 'recommendations',
    'comparison', 'groups', 'items', 'product_id', 'reason', 'fact_refs', 'preferences',
    'kind', 'against_product_id', 'differences', 'field', 'left_product_id',
    'right_product_id', 'unknowns', 'product_ids',
})


def _comparison_format_problem(error: ValueError) -> str:
    """Expose bounded syntax locations/schema fields, never rejected text or values."""
    if isinstance(error, json.JSONDecodeError):
        return f'比较JSON语法无效：第{error.lineno}行第{error.colno}列，请检查数组和对象的闭合。'
    if isinstance(error, ValidationError):
        details = []
        for item in error.errors(include_input=False, include_url=False, include_context=False)[:3]:
            location = '.'.join(
                str(part) if (isinstance(part, str) and part in _COMPARISON_SCHEMA_FIELDS)
                or (type(part) is int and 0 <= part <= 20) else '?'
                for part in item['loc'][:8]
            )
            details.append(location + ': ' + str(item['type'])[:64])
        return ('比较JSON字段不符合Schema：' + '; '.join(details))[:500]
    return '比较JSON结构无效，请按本轮Schema修正。'


_RELATIVE = re.compile(
    r"(?P<weight>重量" + _MODIFIERS + r"(?:更轻|更重|最轻|最重|更大|更小|最大|最小)|"
    r"(?:更轻|更重|最轻|最重)(?!便|巧))|"
    r"(?P<price>价格" + _MODIFIERS + r"(?:更低|更高|最低|最高)|更便宜|更贵|最便宜|最贵)|"
    r"(?P<battery>续航" + _MODIFIERS + r"(?:更长|更短|最长|最短)|(?:更长|更短)(?:的)?续航)"
)


def _name(name: object) -> str:
    return re.sub(r"\s*[（(]\s*合成(?:商品|样品)\s*[）)]", "", str(name or ""))


_USES = (("办公", "office"), ("通勤", "commute"), ("运动", "sport"),
         ("旅行", "travel"), ("游戏", "gaming"), ("居家", "home"))
_HEADING = re.compile(
    r"(?:以下|下面)?(?:是|为)?(?:这)?(?:两|二|2)款(?:耳机|商品)(?:在|的)?"
    r"(?:价格|售价|库存|重量|续航|佩戴方式|主动降噪|降噪|支持情况|、|和|与|及|方面|上|的|\s)+"
    r"(?:比较|对比)(?:如下)?[：:]?"
)
_UNCERTAIN_ATTRIBUTE = (
    r"(?:佩戴)?舒适(?:度|性)?(?:评测|测评)?|久戴(?:体验|表现)|通话(?:效果|表现|质量|清晰度|清晰)|"
    r"(?:主动)?降噪(?:功能|支持情况|效果|性能|参数|等级|深度)?|"
    r"兼容(?:性|版本|机型|情况)?|静音(?:效果|性能)?|护眼(?:效果|认证)?|"
    r"防水(?:等级|性能|功能)?|重量|净重|续航|佩戴方式|适用场景|材质|面料|"
    r"连接方式|连接类型|蓝牙(?:功能|版本|支持情况)?|Bluetooth|麦克风(?:通话)?(?:表现|质量|效果|性能|规格)|"
    r"亮度|色温|轴体|充电功率|充电接口|麦克风规格|适配机型|尺寸|容量|"
    r"隔音(?:效果|表现|性能)?|具体表现|实际体验|认证|检测报告"
)
_UNKNOWN_PROPERTY = re.compile(
    r"(?<!支持)(?<!具备)(?<!通过)(?:" + _UNCERTAIN_ATTRIBUTE + r")"
    r"(?:(?:与|和|及|、)(?:" + _UNCERTAIN_ATTRIBUTE + r"))*"
    r"(?:等)?(?:具体|详细|完整)?(?:参数|资料|信息|情况)?"
    r"(?:两款|两者|两件)?(?:均|都|也)?"
    r"(?:尚未提供|未提供|没有提供|未给出|未标注|未说明|尚未知|未知|不详|"
    + _MISSING_MEASUREMENTS + r")", re.I,
)


def _without_uncertainty(clause: str, subject_names: tuple[str, ...] = ()) -> str:
    def replace_absence(match: re.Match[str]) -> str:
        # An unknown property list cannot erase an assertion whose predicate
        # precedes the matched suffix, such as a claimed safety certification.
        if re.search(r"(?:支持|具备|通过|采用|配备|搭载)[^，,]{0,12}$", clause[:match.start()]):
            return match.group()
        return ""

    clause = _UNKNOWN_PROPERTY.sub(replace_absence, clause)

    def replace_verification(match: re.Match[str]) -> str:
        prefix = re.sub(r"[\s*_'\"‘’“”【】「」]", "", clause[:match.start()])
        named = {re.sub(r"[\s*_'\"‘’“”【】「」]", "", name) + suffix
                 for name in subject_names for suffix in ("", "的")}
        if (prefix not in named and re.fullmatch(
                r"(?:其|它|该商品|该款|这款|本款)?(?:的)?", prefix,
        ) is None):
            return match.group()
        return ""

    # A request to verify an attribute is not an assertion that it exists.
    # Remove only that bounded phrase; all other facts keep their checks.
    clause = re.sub(
        r"(?:" + _UNCERTAIN_ATTRIBUTE + r")"
        r"(?:(?:与|和|及|、)(?:" + _UNCERTAIN_ATTRIBUTE + r"))*"
        r"(?:均|都)?(?:需|需要|应|应该)(?:自行|自己|先|再|进一步)?(?:核对|确认|核实)",
        replace_verification, clause,
    )
    clause = re.sub(
        r"(?:尚未|未|没有)(?:提供|标注|说明)(?:具体|详细|完整)?(?:"
        + _UNCERTAIN_ATTRIBUTE + r")(?:参数|资料|信息|情况)?", "", clause, flags=re.I,
    )
    return re.sub(
        r"(?:不能|无法|不)(?:据此)?(?:保证|判断|确认)(?:具体的)?(?:"
        + _UNCERTAIN_ATTRIBUTE + r")", "", clause, flags=re.I,
    )


def _use_supported(label: str, value: str, subject: dict[str, object]) -> bool:
    uses = subject.get("specifications.use_cases")
    if isinstance(uses, (list, tuple)) and value in uses:
        return True
    words = ("办公", "桌面", "工作", "书写") if value == "office" else (label,)
    return any(_positive_support(word, " ".join(str(subject.get(k, ""))
               for k in ("name", "description"))) for word in words)


def _atomic_claims_supported(
    clause: str, subjects: list[dict[str, object]], constraints: Mapping[str, JsonValue],
) -> bool:
    # A caveat about another attribute cannot exempt a number, enum or stock claim.
    if any(unsupported_effects(clause, subject) for subject in subjects):
        return False
    for match in re.finditer(
        r"(?:售价|单价|价格)(?:为|是|:|：|\s)*(\d+(?:\.\d+)?)|"
        r"(?:CNY|¥|￥)\s*(\d+(?:\.\d+)?)", clause, re.I,
    ):
        amount = Decimal(match.group(1) or match.group(2)) * 100
        if any(s.get("currency") != "CNY" or s.get("price_minor") != amount for s in subjects):
            return False
    for match in re.finditer(r"\b([A-Z]{3})\s*(\d+(?:\.\d+)?)", clause):
        if any(s.get("currency") != match.group(1)
               or s.get("price_minor") != Decimal(match.group(2)) * 100 for s in subjects):
            return False
    for match in re.finditer(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(元|块|人民币|小时|克|kg|g\b|h\b)", clause, re.I,
    ):
        amount, unit = Decimal(match.group(1)), match.group(2).lower()
        if unit in {"元", "块", "人民币"}:
            if any(not _money_supported(clause, match, s, constraints) for s in subjects):
                return False
        else:
            field = "battery_hours" if unit in {"小时", "h"} else "weight_g"
            expected = amount * (1000 if unit == "kg" else 1)
            if any(s.get("specifications." + field) != expected for s in subjects):
                return False
    for match in re.finditer(
        r"(?:库存|现货|可用量|有货|剩余|还剩)(?:为|有|是|各|:|：|约|\s)*(\d+)", clause,
    ):
        if any(type(s.get("available")) is not int or s["available"] != int(match.group(1))
               for s in subjects):
            return False
    for status in re.finditer(r"售罄|缺货|无货|没有现货|有货|有现货|现货(?=\s*\d)", clause):
        positive = status.group() in {"有货", "有现货", "现货"}
        negated = re.search(r"(?:并非|不是|不|没有)\s*$", clause[:status.start()]) is not None
        expected_available = positive is not negated
        if any(type(s.get("available")) is not int
               or (cast(int, s["available"]) > 0) is not expected_available for s in subjects):
            return False
    for label, value in (("入耳式", "in_ear"), ("头戴式", "over_ear"), ("贴耳式", "on_ear")):
        for style in re.finditer(label, clause):
            negated = re.search(
                r"(?:并非|不是|不属于|排除|不要|拒绝|不接受|非)\s*$", clause[:style.start()],
            ) is not None
            if any(s.get("specifications.wearing_style") is None
                   or (s.get("specifications.wearing_style") == value) is negated
                   for s in subjects):
                return False
    for label, value in _USES:
        if (re.search(r"适合|适用于|适用场景|公开规格|场景(?:含|包含)", clause) and label in clause
                and any(not _use_supported(label, value, s) for s in subjects)):
            return False
    if any(_missing_public_labels(clause, s) for s in subjects):
        return False
    if re.search(r"未知|不详|(?:尚未|未|没有)(?:提供|标注|说明|给出)", clause):
        for label, field in (("重量|净重", "specifications.weight_g"),
                             ("续航", "specifications.battery_hours"),
                             ("降噪(?:功能|支持情况)?", "specifications.noise_cancelling"),
                             ("佩戴方式|佩戴形式", "specifications.wearing_style"),
                             ("适用场景", "specifications.use_cases"),
                             ("库存|现货|可用量", "available")):
            absence = (r"(?:" + label + r")(?:(?:与|和|及|、)(?:"
                       + _UNCERTAIN_ATTRIBUTE + r"))*"
                       r"(?:等)?(?:规格|参数|资料|信息|情况)?(?:两款|两者|两件)?(?:均|都|也)?"
                       r"(?:尚未提供|未提供|未给出|未标注|未知|不详)|"
                       r"(?:尚未|未|没有)(?:提供|标注|说明|给出)(?:" + label + r")"
                       r"(?!效果|性能|深度|参数细节|具体)")
            if re.search(absence, clause) and any(
                s.get(field) is not None and s.get(field) != () for s in subjects
            ):
                return False
    return True


def _reference_context(
    text: str, subjects: list[dict[str, object]], active: list[dict[str, object]],
) -> list[dict[str, object]]:
    from ecommerce_agent.agent.runtime.interaction import ordinal_index

    for clause in re.split(_CLAUSE_BREAK, text):
        ordinals = [m for m in re.finditer(
            r"第\s*([一二三四五六七八九十0-9]+)\s*(?:款|件|个)", clause,
        ) if not inside_product_name(
            clause,m.start(),m.end(),tuple(str(s['name']) for s in subjects),
        )]
        if ordinals:
            indices = [ordinal_index(m.group(1)) for m in ordinals]
            active = ([subjects[i] for i in dict.fromkeys(indices)
                       if i is not None and i < len(subjects)]
                      if all(i is not None and i < len(subjects) for i in indices) else [])
        elif re.search(r"另一款|另外一款|另一件|另一个", clause):
            active = ([s for s in subjects if s is not active[0]]
                      if len(active) == 1 and len(subjects) == 2 else [])
        else:
            named = _mentioned_subjects(clause, subjects)
            if named:
                active = named
            elif re.search(r"两款|两者|两件|均|都|每款|全部", clause):
                active = subjects
    return active


def _unobserved_product_claim(text: str, subjects: list[dict[str, object]]) -> bool:
    categories = r"耳机|键盘|音箱|台灯|充电器|支架|杯|雨伞|收纳包|花瓶|香氛|扩香器"
    names = {str(s['name']) for s in subjects}
    for clause in re.split(_CLAUSE_BREAK, text):
        clause = re.sub(r"^\s*(?:当前|目前|本次|公开资料显示|公开资料标注)*", "", clause)
        claim = re.match(
            r"(?P<name>[\w\u4e00-\u9fff]{1,60}(?:" + categories + r")(?:[A-Za-z0-9]+)?)"
            r"(?:的)?(?:均|都|也)?(?:有现货|有货|库存|售价|价格|支持|具备|采用|配备|搭载|重量|续航)",
            clause,
        )
        if claim is None:
            continue
        identity = claim['name']
        if all(part in names for part in re.split(r"与|和|及|、", identity)):
            continue
        if re.fullmatch(
            r"(?:这|那)?(?:(?:两|二|2|每|各|所有|全部)(?:款|件)?)?"
            r"(?:头戴式?|入耳式?|贴耳式?|机械|阅读)?(?:" + categories + r")", identity,
        ) is None:
            return True
    return False


def _choices_supported(
    text: str, subjects: list[dict[str, object]], constraints: Mapping[str, JsonValue],
    preference_fields: tuple[str, ...],
) -> bool:
    active = subjects
    for sentence in re.split(r"[。；;！？!?\n]", text):
        previous_choice_end = 0
        condition_start = 0
        context_end = 0
        for choice in re.finditer(
            r"(?:推荐|考虑|选择(?:是|为)?|选购|建议购买|可选|优先选|建议选|可以选(?:择)?)"
            r"([^，,。；;！？!?\n：:]{1,80})", sentence,
        ):
            # Considering an attribute is not selecting a product. Only this
            # exact verb/object match is exempt; every factual claim and later
            # product choice in the same sentence still undergoes validation.
            factor = (r"(?:高|低)?预算|价格|价钱|花费|重量|轻便|续航|"
                      r"(?:输入|照明|阅读|办公|通勤)(?:场景|用途|需求)")
            if choice.group().startswith('考虑') and re.fullmatch(
                r'(?:' + factor + r')(?:(?:和|与|及|、)(?:' + factor + r'))*',
                choice.group(1).strip(),
            ):
                continue
            active = _reference_context(sentence[context_end:choice.start()], subjects, active)
            context_end = choice.end()
            targets = [s for s in subjects if str(s["name"]) in choice.group(1)]
            pronoun = re.fullmatch(r"它|这款|该款|这件", choice.group(1).strip())
            if not targets and pronoun and len(active) == 1:
                targets = active
            if not targets:
                return False
            features = constraints.get("required_features") or ()
            for target in targets:
                source = {**target, "name": target.get("_source_name", target["name"])}
                if (not _eligible(source, constraints, preference_fields)
                        or not isinstance(features, (list, tuple)) or any(
                            not isinstance(feature, str) or not _positive_support(
                                feature, str(source["name"]) + " "
                                + str(source.get("description", "")),
                            ) for feature in features
                        )):
                    return False
            remaining = "" if pronoun else choice.group(1)
            for target in targets:
                remaining = remaining.replace(str(target["name"]), "")
            remaining = re.sub(r"[（(]\s*合成(?:商品|样品)\s*[）)]", "", remaining)
            remaining = re.sub(
                r"[\s0-9.¥￥()（）*_'\"‘’“”【】「」]+|CNY|元|或者|或|和|与|及|、|"
                r"这款|那款|这件|那件|的|商品|作为参考|来比较|先看看", "", remaining,
            )
            if remaining:
                return False
            requirement = sentence[:choice.start()]
            # Two complete purpose alternatives may have different requirements.
            # A nested budget/other condition does not cancel an enclosing need.
            if previous_choice_end:
                branch = re.search(r"(?:如果|若)以[^，,]{1,40}为主",
                                   requirement[previous_choice_end:])
                previous = requirement[condition_start:previous_choice_end]
                if (branch and re.search(r"(?:如果|若)以[^，,]{1,40}为主", previous)
                        and not re.search(r"预算|价格|价钱|便宜|省钱|少花", branch.group())):
                    condition_start = previous_choice_end + branch.start()
                capability_branch = re.search(
                    r"(?:如果|若)(?:你)?(?:不需要|无需|不要求|不看重|不重视|不用|需要|重视|看重|要求)"
                    r"(?:主动)?降噪", requirement[previous_choice_end:],
                )
                if capability_branch:
                    condition_start = previous_choice_end + capability_branch.start()
                # A completed preference alternative without an enclosing if
                # can be followed by a separate wish to spend less. An outer
                # capability need still applies to a nested budget condition.
                budget_alternative = re.match(
                    r"[，,\s]*(?:而|则)?(?:想|希望|更希望)(?:控制|节省|降低)(?:预算|花费|支出)",
                    requirement[previous_choice_end:],
                )
                if budget_alternative and re.fullmatch(
                    r"(?:你)?更?(?:看重|重视)[^，,]{1,80}", previous,
                ):
                    condition_start = previous_choice_end + budget_alternative.start()
            previous_choice_end = choice.end()
            requirement = requirement[condition_start:]
            needs = re.findall(
                r"(不需要|无需|不要求|不看重|不重视|不用|需要|重视|看重|要求|需)(?:主动)?降噪",
                requirement,
            )
            if ((any(need in {'需要','重视','看重','要求','需'} for need in needs)
                 or re.search(r"以(?:主动)?降噪为主", requirement))
                    and any(s.get("specifications.noise_cancelling") is not True for s in targets)):
                return False
            active = targets
        active = _reference_context(sentence[context_end:], subjects, active)
    return True


def _comparison_supported(
    text: str, subjects: list[dict[str, object]], constraints: Mapping[str, JsonValue],
    preference_fields: tuple[str, ...] = (),
    *, scope_product_id: str | None = None,
) -> bool:
    """Check relative claims against this ordered comparison, never a market pool."""
    text = re.sub(r"\s*[（(]\s*合成(?:商品|样品)\s*[）)]", "", text)
    scoped = ([s for s in subjects if str(s.get('product_id')) == scope_product_id]
              if scope_product_id is not None else subjects)
    if (not scoped or _unsupported_capability_use(text, scoped)
            or not _choices_supported(text, scoped, constraints, preference_fields)):
        return False
    checked_differences = strip_verified_differences(
        text, subjects, aliases=_subject_aliases(subjects),
    )
    if checked_differences is None:
        return False
    checked_relations = strip_verified_relations(checked_differences, subjects)
    if checked_relations is None:
        return False
    text = checked_relations
    if _unobserved_product_claim(text, subjects):
        return False
    active = scoped
    checked = []
    for clause in re.split(_CLAUSE_BREAK, text):
        if _HEADING.fullmatch(clause.strip()):
            continue
        named = _mentioned_subjects(clause, scoped)
        if named:
            active = named
        if re.search(r"均|都|每款|两款|两者|全部", clause) and not named:
            active = subjects
        if any(known_numeric_absence(clause, subject) for subject in active):
            return False
        if not _atomic_claims_supported(clause, active, constraints):
            return False
        for match in reversed(list(_RELATIVE.finditer(clause))):
            if inside_product_name(
                clause,match.start(),match.end(),tuple(str(s['name']) for s in subjects),
            ):
                continue
            if (len(active) != 1 or re.search(
                    r"全网|全球|全世界|世界|全国|市面|市场|所有商品|同类商品", clause)
                    or re.search(r"不|并非|不是|未必|没有", clause[:match.end()])):
                return False
            field = ("price_minor" if match.lastgroup == "price" else
                     "specifications.weight_g" if match.lastgroup == "weight" else
                     "specifications.battery_hours")
            values = [s.get(field) for s in subjects]
            if any(type(v) is not int or v < 0 for v in values):
                return False
            if field == "price_minor":
                currencies = {s.get("currency") for s in subjects}
                if (len(currencies) != 1
                        or not re.fullmatch(r"[A-Z]{3}", str(next(iter(currencies))))):
                    return False
            own = cast(int, active[0][field])
            other = [cast(int, s[field]) for s in subjects if s is not active[0]]
            high = bool(re.search(
                r"更重|最重|重量更大|重量最大|更高|最高|更贵|最贵|更长|最长", match.group(),
            ))
            best = "最" in match.group()
            if not other or not all(
                (own >= value if best else own > value) if high else
                (own <= value if best else own < value) for value in other
            ):
                return False
            # The remaining prose still undergoes identity, numeric and property checks.
            clause = clause[:match.start()] + clause[match.end():]
        if re.search(
            r"(?:已经|已|为你)(?:成功|为你)?(?:下单|支付|付款|购买|退款|创建订单)", clause,
        ):
            return False
        remaining = _without_uncertainty(clause, tuple(str(s['name']) for s in active))
        if re.search(r"认证|检测报告|更安静|更加安静|通话清晰", remaining) and any(
            not _positive_support(remaining, " ".join(
            str(s.get(k, "")) for k in ("name", "description")
            )) for s in active
        ):
            return False
        checked.append(remaining)
    return not _unsupported_text(
        "，".join(checked), scoped, constraints, skip_unknown_clauses=False,
    )


def _matches_request(result: ToolSuccess, request: ToolCallRequest | None) -> bool:
    if request is None or not isinstance(result.output, Mapping):
        return False
    items = result.output.get("items")
    expected = request.arguments.get("product_ids")
    if not isinstance(items, (list, tuple)) or not isinstance(expected, (list, tuple)):
        return False
    actual = tuple(row.get("product_id") for row in items if isinstance(row, Mapping))
    return len(actual) == len(items) == len(expected) and actual == tuple(expected)


def _without_unproved_effects(
    comparison: ComparisonExplanation, subjects: list[dict[str, object]],
) -> ComparisonExplanation | None:
    """Bounded repair candidate only; the entire comparison must still be revalidated."""
    by_id = {str(subject['product_id']): subject for subject in subjects}
    changed = False
    groups = []
    for group in comparison.groups:
        items = []
        for item in group.items:
            subject = by_id.get(str(item.product_id))
            if subject is None:
                return None
            reason = omit_unsupported_effects(item.reason, subject)
            if not reason.strip():
                return None
            changed = changed or reason != item.reason
            items.append(item.model_copy(update={'reason': reason}))
        groups.append(group.model_copy(update={'items': tuple(items)}))
    return comparison.model_copy(update={'groups': tuple(groups)}) if changed else None

def verify_shopping_comparison(
    content: str,
    observations: tuple[ToolExecutionResult, ...],
    *,
    constraints: Mapping[str, JsonValue],
    preference_fields: tuple[str, ...] = (),
    user_message: str = "",
    requests: tuple[ToolCallRequest, ...] = (),
    max_answer_bytes: int | None = None,
    structured_response_requested: bool = False,
) -> tuple[str, TaskOutcomeBlock]:
    comparisons = tuple(r for r in observations
                        if isinstance(r, ToolSuccess) and r.tool_name == "compare_products")
    by_request = {r.tool_call_id: r for r in requests if r.name == "compare_products"}
    if requests and any(
        not _matches_request(r, by_request.get(r.tool_call_id)) for r in comparisons
    ):
        text = "比较结果与本轮明确指定的商品不一致，请重新选择要比较的商品。"
        return text, TaskOutcomeBlock(data=TaskOutcome(
            task_mode="shopping", intent="compare", outcome="unknown", summary=text,
            constraints=dict(constraints), issues=("比较对象与获准查询的有序ID不一致。",),
            answer_origin="fallback",
        ))
    envelope = None
    structured = False
    format_problem = None
    try:
        normalized = normalized_shopping_json(content)
        raw = json.loads(normalized)
        structured = isinstance(raw,dict) and 'comparison' in raw
        envelope = (ShoppingComparisonEnvelope.model_validate_json(normalized) if structured
                    else ShoppingEnvelope.model_validate_json(normalized))
        legacy_content = envelope.model_dump_json(exclude={"recommendations",'comparison'})
    except (ValueError, ValidationError) as error:
        format_problem = _comparison_format_problem(error)
        legacy_content = content
    text, block = verify_task_answer(
        "shopping", legacy_content, observations, intent="compare",
        constraints_override=constraints, preference_fields=preference_fields,
        user_message=user_message,
    )

    products = _products(list(comparisons))
    successful = [r for r in observations if isinstance(r, ToolSuccess)]
    latest = _products(successful)
    fields = ("name", "description", "price_minor", "currency", "available", "specifications")
    stale = any(any(product.get(field) != latest[identity][0].get(field) for field in fields)
                for identity, (product, _, _) in products.items())
    by_observation = {r.tool_call_id: r for r in successful}
    selected_facts = []
    for fact in observed_product_facts(successful):
        entity, _ = _fact_entity(by_observation[fact.tool_call_id].output, fact.path)
        if entity is not None and entity[0] == "product_id" and entity[1] in products:
            selected_facts.append(fact)
    block = block.model_copy(update={"data": block.data.model_copy(update={
        "facts": tuple(selected_facts),
    })})
    subjects = []
    for identity in products:
        product = latest[identity][0]
        subject = {**product, "name": _name(product.get("name")),
                   "_source_name": product.get("name")}
        specifications = product.get("specifications")
        if isinstance(specifications, Mapping) and specifications.get("source"):
            subject.update({"specifications." + str(k): v for k, v in specifications.items()})
        subjects.append(subject)
    issues = list(block.data.issues)
    if format_problem is not None:
        issues.append(format_problem)
    if (isinstance(envelope,ShoppingComparisonEnvelope) and envelope.comparison is not None
            and not issues and block.data.outcome == 'verified'):
        try:
            if envelope.recommendations or envelope.outcome != 'answer':
                raise ComparisonValidationError('比较不能额外加入推荐集合。')
            comparison = envelope.comparison
            effect_issue = None
            try:
                structured_text, required_facts = render_structured_comparison(
                    comparison,envelope.content,envelope.facts,observations,requests,
                    constraints,preference_fields,
                )
            except ComparisonValidationError:
                repaired = _without_unproved_effects(comparison, subjects)
                if repaired is None:
                    raise
                structured_text, required_facts = render_structured_comparison(
                    repaired,envelope.content,envelope.facts,observations,requests,
                    constraints,preference_fields,
                )
                comparison = repaired
                effect_issue = ('同商品公开资料未证明所述数量效果，已省略该部分；'
                                '其余比较内容已核对。')
                structured_text = effect_issue + '\n\n' + structured_text
            structured_block = block.model_copy(update={'data':block.data.model_copy(update={
                'facts':required_facts,'summary':effect_issue or envelope.content,
                'comparison_details':comparison,
                'answer_origin':'fallback' if effect_issue else 'grounded',
                'issues':(effect_issue,) if effect_issue else (),
            })})
            if (len(structured_block.model_dump_json().encode()) > MAX_PRESENTATION_BYTES//2
                    or (max_answer_bytes is not None
                        and len(structured_text.encode()) > max_answer_bytes)):
                raise ComparisonValidationError(
                    '比较说明和必要引用过多，请缩小范围或精简理由。',
                )
            return structured_text,structured_block
        except ComparisonValidationError as error:
            stale = stale or error.stale
            issues.extend('结构化比较未通过核对：' + issue
                          for issue in (error.issues or (str(error),)))
        except (ValueError,TypeError,KeyError,IndexError):
            issues.append('结构化比较的对象、字段或来源无法核实。')
    if not structured and envelope is not None and not issues and block.data.outcome == "verified":
        try:
            by_id = by_observation
            identities = {_fact_entity(by_id[c.tool_call_id].output,
                                      c.path.removeprefix("output."))[0]
                          for c in envelope.facts}
            valid = (
                envelope.outcome == "answer" and not envelope.recommendations and not stale
                and 2 <= len(subjects) <= 20
                and len({s["name"] for s in subjects}) == len(subjects)
                and all(s["name"] and str(s["name"]) in envelope.content for s in subjects)
                and identities == {("product_id", identity) for identity in products}
                and _comparison_supported(
                    envelope.content, subjects, constraints, preference_fields,
                )
            )
        except (ValueError, TypeError, KeyError, IndexError):
            valid = False
        if valid:
            return envelope.content, block.model_copy(update={"data": block.data.model_copy(update={
                "summary": envelope.content[:1000], "answer_origin": "grounded",
            })})
    abstained = (envelope is not None and envelope.outcome in {"unknown", "needs_input"}
                 and not envelope.facts and not envelope.recommendations and not issues)
    if not abstained:
        if structured or structured_response_requested:
            issues.append(
                '比较说明未通过核对，只修正JSON并保留comparison.groups，content填写比较说明。'
                '每组对应真实tool_call_id和有序items，逐件reason/fact_refs独立。'
                '选择条件放preferences，差值只选differences字段和双方ID，缺失资料放unknowns。'
                'comparison对象仅包含groups；differences和unknowns位于每个group内部，与items并列。'
                '先确保所有对象和数组正确闭合，返回一份完整有效的JSON。'
                '不把这些内容再写回自由长段落，不输出工具调用文本。'
            )
        else:
            issues.append(
                "比较说明未通过核对：只比较本次对象，逐件使用完整名称及非空标量事实，"
                "说明用途或预算取舍与未知规格，不新增推荐或承诺。"
                "本轮查询已经完成，只返回符合给定Schema的最终JSON，不输出工具调用文本。"
                "差值每项重复两个完整名称，不省略为后续的重多少克或长多少小时；"
                "缺失规格逐项写作某商品的某字段尚未提供。"
            )
    limitation = "自然比较说明未通过核对，以下仅列当前可核实的商品事实，尚不能完整说明取舍。"
    if stale:
        limitation = "比较后获得了更新资料，先前比较已过期。以下仅列最新可核实事实，请重新比较。"
        issues.append("后续读取已改变当前比较中的商品资料，不能沿用旧比较正文和卡片。")
    fallback = block.model_copy(update={"data": block.data.model_copy(update={
        "issues": tuple(issues[:20]), "summary": limitation, "answer_origin": "fallback",
        **({"outcome": "unknown"} if stale else {}),
    })})
    rows = [f"- {f.subject or ''} · {f.label}：{f.display_value}" for f in selected_facts]
    facts_text = "\n".join(rows) if rows else text
    return limitation + "\n\n" + facts_text, fallback
