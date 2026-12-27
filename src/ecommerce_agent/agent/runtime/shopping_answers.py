"""Validate shopping explanations without replacing the model's ordered choices."""

# ruff: noqa: RUF001
import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Literal, cast
from uuid import UUID

from pydantic import Field, JsonValue, ValidationError

from ecommerce_agent.agent.models.dialogue import (
    FactReference,
    Recommendation,
    RevisionPlan,
    TurnIntent,
    preserved_replacement_positions,
    replacement_reference,
    requested_recommendation_count,
)
from ecommerce_agent.agent.runtime.connection_evidence import (
    affirmative_choice,
    connection_state,
    unsupported_connection_use,
)
from ecommerce_agent.agent.runtime.constraint_claims import constraint_claim_text
from ecommerce_agent.agent.runtime.explanation_evidence import (
    explanation_indices,
    temporal_claim_view,
)
from ecommerce_agent.agent.runtime.known_spec_absence import known_numeric_absence
from ecommerce_agent.agent.runtime.recommendation_differences import verified_recommendation_text
from ecommerce_agent.agent.runtime.recommendation_focus import unrequested_purpose_switch
from ecommerce_agent.agent.runtime.replacement_claims import replacement_claim_text
from ecommerce_agent.agent.runtime.shopping_arrangements import (
    arrangement_overview,
    operation_claim_text,
    unsupported_ranking_claim,
    verified_operation,
)
from ecommerce_agent.agent.runtime.shopping_explanations import (
    explanation_claim_text,
    explanation_overview,
    ordered_explanations,
)
from ecommerce_agent.agent.runtime.shopping_quality import EvidenceFailure, FailureCategory
from ecommerce_agent.agent.runtime.subject_spans import inside_product_name, product_alias_indices
from ecommerce_agent.agent.runtime.task_results import _Envelope, _fact_entity, _read
from ecommerce_agent.agent.runtime.user_context_claims import (
    has_user_preference_evidence,
    unsupported_user_context,
)
from ecommerce_agent.presentation.customer_text import decorate_fact
from ecommerce_agent.presentation.dialogue_answers import (
    _eligible,
    _products,
    observed_product_facts,
)
from ecommerce_agent.presentation.models import (
    Presentation,
    ProductComparisonBlock,
    ProductData,
    ProductDetailBlock,
    ProductSearchBlock,
    ProductSearchData,
)
from ecommerce_agent.presentation.task_models import (
    RecommendationOperation,
    RemovedRecommendationEvidence,
    TaskFact,
    TaskOutcome,
    TaskOutcomeBlock,
)
from ecommerce_agent.tools.contracts import ToolExecutionResult, ToolSuccess


class ShoppingEnvelope(_Envelope):
    recommendations: tuple[Recommendation, ...] = Field(default=(), max_length=20)


def normalized_shopping_json(content: str) -> str:
    """Accept one complete JSON fence, never extract JSON from arbitrary surrounding text."""
    stripped = content.strip()
    match = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*)\r?\n```", stripped, re.I | re.S)
    return match.group(1).strip() if match else stripped


def _unique_references(references: tuple[FactReference, ...]) -> tuple[FactReference, ...]:
    seen: set[tuple[str, str]] = set()
    result: list[FactReference] = []
    for reference in references:
        key = (reference.tool_call_id, reference.path.removeprefix("output."))
        if key not in seen:
            seen.add(key)
            result.append(reference)
    return tuple(result)


_MISSING_NOISE = re.compile(
    r"(?:(?:(?:也|并|尚|暂)?未(?:提供|标注|说明|提及|提到)|没有(?:提供|标注|提及|提到))\s*"
    r"(?:是否支持)?(?:主动)?降噪(?:功能|支持情况)?(?:资料|信息)?"
    r"(?!功能|支持情况|效果|参数|性能)|"
    r"(?:主动)?降噪(?:功能|支持情况)?(?:资料|信息)?(?:尚|暂)?(?:未知|不详|未提供|未标注))"
    r"(?:\s*(?:是否支持|支持与否|(?:为|是|:|：)\s*(?:不支持|支持|true|false|是|否)))?"
    r"(?=\s*(?:$|[，。；,;！？!?、]))", re.I,
)


def _correct_known_spec_absence(
    text: str, product: Mapping[str, object],
) -> tuple[str, tuple[str, ...]]:
    specs = product.get("specifications")
    if (not isinstance(specs, Mapping) or not isinstance(specs.get("source"), str)
            or not specs.get("source")):
        return text, ()
    fields = []
    for label, field, unit in (("重量", "weight_g", "克"),
                               ("续航", "battery_hours", "小时")):
        value = specs.get(field)
        if type(value) is not int:
            continue
        pattern = re.compile(
            r"(?P<boundary>^|[，。；,;！？!?\n])\s*" + label
            + r"(?:(?:等|与|和|及|、)(?P<other>[^，。；,;！？!?\n]{1,20}?))?"
            + r"(?P<absence>(?:资料|信息|参数|情况)?(?:尚未|暂未|未|没有)"
            r"(?:提供|标注|说明)|(?:尚)?未知|不详)"
            r"(?=$|[，。；,;！？!?\n])"
        )

        def replace_absence(
            match: re.Match[str], supported: str = f"公开规格标注{label}{value}{unit}",
        ) -> str:
            other = match.group("other")
            return (match.group("boundary") + supported
                    + ("；" + other + match.group("absence") if other else ""))

        text, changed = pattern.subn(replace_absence, text)
        if changed:
            fields.append("specifications." + field)
    return text, tuple(fields)


def previous_outcome(previous: Presentation | None) -> TaskOutcome | None:
    return (
        next(
            (
                b.data
                for b in reversed(previous.blocks)
                if isinstance(b, TaskOutcomeBlock) and b.data.task_mode == "shopping"
            ),
            None,
        )
        if previous
        else None
    )


_UNKNOWN = (
    r"未知|未提供|没有.*(?:信息|依据|了解|偏好|习惯|历史|记录)|不保证|不能|无法|不确定|尚未|"
    r"需.*(?:核对|确认)|不了解|还不|暂不|尚不|不清楚|不掌握|未了解|不够了解|"
    r"无(?:相关)?(?:数据|资料|记录|信息)|缺少.*(?:资料|数据)"
)
_CATEGORIES = (
    "耳机",
    "键盘",
    "音箱",
    "台灯",
    "充电器",
    "支架",
    "杯",
    "雨伞",
    "收纳包",
    "花瓶",
    "香氛",
    "扩香器",
)
_ATTRIBUTES = (
    r"静音|兼容[^，。；,;！？!?]{0,20}|护眼|护腰|防水|免费送货|包邮|销量第一|最畅销|"
    r"蓝牙\s*(?:\d+(?:\.\d+)?)?|Bluetooth\s*(?:\d+(?:\.\d+)?)?|铝合金|RGB|"
    r"降噪|耐用|抗摔|防尘|无线|有线|快充|背光|人体工学|真皮|不锈钢|纯棉|"
    r"(?:完全|彻底)(?:隔绝|消除|屏蔽)(?:所有|全部)?(?:噪音|噪声)|"
    r"(?:采用|配备|搭载|具备)([^，。；,;！？!?]{1,30})"
)
_CLAUSE_BREAK = r"[，。；,;！？!?\n]|但是|不过|但|而且|并且|且"
_MISSING_PUBLIC_LABEL = re.compile(
    r"(?P<other>(?:(?:容量|尺寸|重量|轴体|功率|适配机型)(?:与|和|及|、))*)"
    r"(?P<qualifier>(?:完整|具体|详细)(?:的)?)?"
    r"(?P<attribute>材质|面料|连接方式|连接类型|蓝牙(?:功能|支持情况)?|Bluetooth)"
    r"(?P<absence>(?:资料|信息|情况)?(?:尚未|暂未|未|没有)(?:提供|标注|说明)|未知|不详)",
    re.I,
)
_MISSING_PUBLIC_LABEL_REVERSE = re.compile(
    r"(?:尚未|暂未|未|没有)(?:提供|标注|说明)"
    r"(?P<qualifier>(?:完整|具体|详细)(?:的)?)?"
    r"(?P<attribute>材质|面料|连接方式|连接类型|蓝牙(?:功能|支持情况)?|Bluetooth)"
    r"(?:资料|信息|情况)?(?![\u4e00-\u9fff])", re.I,
)
_MATERIAL_LABELS = (
    "帆布", "纯棉", "真皮", "不锈钢", "铝合金", "硅胶", "玻璃", "陶瓷", "尼龙", "涤纶",
)
_SIZE_CLAIM = re.compile(
    r"小巧|紧凑|迷你|纤薄|轻薄|不占(?:地|空间)|(?:节省|节约)(?:桌面)?空间|省空间|"
    r"(?:占地|占用空间|体积|尺寸|机身)(?:很|较|相对|非常)?(?:不大|小)|"
    r"\d+(?:\.\d+)?\s*(?:毫米|厘米|mm\b|cm\b)", re.I,
)
_PHYSICAL_COMPARISON = re.compile(
    r"(?:最|更)(?:轻便|轻巧|小巧|紧凑|省空间|不占空间)|"
    r"(?:最|更)(?:轻|重|小|大|薄|厚)(?=的|了|一些|一点|一款|仅|只有|约|[，。；,;！？!?]|$)|"
    r"(?:重量|体积|尺寸|机身|占地)(?:最|更)(?:轻|重|小|大|薄|厚)|"
    r"(?<!对)比(?!较|对)[^，。；,;！？!?]{1,20}"
    r"(?:轻|重|小|大|薄|厚)(?!要|视)(?:一些|一点|得多|很多)?"
)
_SELECTION_TRANSITION = re.compile(
    r"(?:第|前|后)[一二三四五六七八九十两0-9]+[款件项个][^，。；,;！？!?]{0,18}"
    r"(?:保留|沿用|照旧|保持不变|原为|原来是|之前是)|"
    r"(?:保留|沿用|替换|换掉)[^，。；,;！？!?]{0,12}"
    r"(?:第|前|后)[一二三四五六七八九十两0-9]+[款件项个]|"
    r"第[一二三四五六七八九十两0-9]+[款件项个](?:的商品)?(?:已经|已)?"
    r"(?:换好|换成|更换为|替换为)"
)


def _missing_public_labels(
    text: str, evidence: Mapping[str, object],
) -> list[tuple[re.Match[str], str, str]]:
    """Only a generic absence contradicts an explicit public label, not its details."""
    matches = []
    candidates = sorted(
        [match for pattern in (_MISSING_PUBLIC_LABEL, _MISSING_PUBLIC_LABEL_REVERSE)
         for match in pattern.finditer(text)], key=lambda match: match.start(),
    )
    for match in candidates:
        # A following detail qualifies the absence too: e.g. 未提供具体比例.
        if match.group("qualifier") or re.match(
            r"\s*(?:具体|完整|详细|比例|成分|参数|版本|型号)", text[match.end():],
        ):
            continue
        attribute = match.group("attribute")
        labels = (
            _MATERIAL_LABELS if attribute in {"材质", "面料"}
            else ("蓝牙", "Bluetooth", "有线", "无线", "USB")
            if attribute in {"连接方式", "连接类型"} else ("蓝牙", "Bluetooth")
        )
        support = next((
            (field, label) for field in ("name", "description") for label in labels
            if isinstance(evidence.get(field), str)
            and _positive_support(label, str(evidence[field]))
            and not re.search(r"非\s*" + re.escape(label), str(evidence[field]), re.I)
        ), None)
        if support:
            matches.append((match, *support))
    return matches


def _correct_missing_public_labels(
    text: str, evidence: Mapping[str, object],
) -> tuple[str, tuple[str, ...]]:
    fields = []
    for match, field, label in reversed(_missing_public_labels(text, evidence)):
        # Do not leave a dangling conjunction for an unrecognized joint absence claim.
        if match.start() and text[match.start() - 1] in "与和及、":
            continue
        other = match.groupdict().get("other")
        replacement = (other[:-1] + match.group("absence") + "；") if other else ""
        replacement += ("公开名称" if field == "name" else "公开介绍") + "提及" + label
        text = text[:match.start()] + replacement + text[match.end():]
        fields.append(field)
    return text, tuple(dict.fromkeys(fields))


def _unsupported_physical_claim(text: str, evidence: Mapping[str, object]) -> bool:
    # Per-item facts cannot establish a comparison pool, even with a known weight.
    if _PHYSICAL_COMPARISON.search(text):
        return True
    public_text = " ".join(str(evidence.get(k, "")) for k in ("name", "description"))
    return any(not _positive_support(match.group(0), public_text)
               for match in _SIZE_CLAIM.finditer(text))


def _size_negated(prefix: str) -> bool:
    count = 0
    while match := re.search(r"(?:不是|并非|不属于)\s*$", prefix):
        count += 1
        prefix = prefix[:match.start()]
    return count % 2 == 1


def _unsupported_attributive_size(text: str, subjects: list[dict[str, object]]) -> bool:
    """Bind a dimension before an observed noun to that product, not a sibling's facts."""
    names = tuple(str(subject.get("name", "")) for subject in subjects)
    # Resolve suffix nouns from observed names rather than enumerating product categories.
    stems = [re.sub(r"(?:\([^()]+\)|（[^（）]+）)$", "", name).rstrip() for name in names]
    aliases = {name[index:] for name in stems for index in range(len(name) - 1)}
    if not aliases:
        return False
    pattern = re.compile(
        r"(?P<dimension>[小大薄厚宽窄长短])(?P<form>(?:型|号|款)?(?:的)?)(?P<noun>"
        + "|".join(re.escape(alias) for alias in sorted(aliases, key=len, reverse=True)) + ")"
    )
    cursor = 0
    for clause in re.split(_CLAUSE_BREAK, text):
        start = text.find(clause, cursor)
        cursor = start + len(clause)
        for match in pattern.finditer(clause):
            before, after = clause[:match.start()], clause[match.end():]
            negated = _size_negated(before)
            if inside_product_name(clause, match.start(), match.end(), names) and not negated:
                continue
            # Only a question, denial or user need attached to this claim is exempt.
            # An unrelated unknown property elsewhere in the clause grants no exemption.
            qualified = re.search(
                r"(?:是否|是不是|不确定是否)(?:是|为|属于)?\s*$|"
                r"(?:不能|无法|没有(?:足够)?(?:依据|证据))(?:据此)?(?:说|认为|断定|确认|判断|称)"
                r"(?:它|这款|该款|这|是|为|属于|成|作){0,8}\s*$",
                before,
            )
            if qualified and re.search(r"(?:并非|不是|没有|不)\s*$", before[:qualified.start()]):
                qualified = None
            if qualified or re.match(r"的(?:说法|描述|判断)(?:没有依据|不成立|尚未证实)", after):
                continue
            indices = product_alias_indices(match.group("noun"), names)
            mentioned = _mentioned_subjects(before, subjects)
            if mentioned:
                relevant = {index for index in indices if subjects[index] in mentioned}
                if relevant or re.search(r"(?:是|为|属于|作为)\s*$", before):
                    indices = relevant
            ordinal = re.search(
                r"第\s*([一二三四五六七八九十0-9]+)\s*(?:款|件|个)"
                r"(?:的商品)?(?:是|为|属于|作为|的)?\s*$", before,
            )
            if ordinal and not inside_product_name(before, ordinal.start(), ordinal.end(), names):
                from ecommerce_agent.agent.runtime.interaction import ordinal_index

                index = ordinal_index(ordinal.group(1))
                indices = indices & {index} if index is not None else set()
            if not indices:
                return True
            if re.search(
                r"(?:你|您|用户)(?:想要|需要|希望有|寻找|想买)(?:一[款个只])?\s*$", before,
            ):
                # A need alone is not a size fact; offering this item to satisfy
                # that need still requires its own size evidence, even after a comma.
                tail = re.split(r"[。！？!?\n]", text[start + match.end():], maxsplit=1)[0]
                if not affirmative_choice(tail, tuple(names[index] for index in indices)):
                    continue
            for index in indices:
                public = " ".join(
                    str(subjects[index].get(field, "")) for field in ("name", "description")
                )
                supported = False
                for evidence in pattern.finditer(public):
                    if not (evidence.group("dimension") == match.group("dimension")
                    # A leading character in a longer public name can be a brand,
                    # not a size modifier (e.g. 小满...). Require the same noun or
                    # an explicit dimensional form such as 小号/小型 before another alias.
                    and (evidence.group("noun") == match.group("noun") or evidence.group("form"))
                            and index in product_alias_indices(evidence.group("noun"), names)):
                        continue
                    prefix = re.split(_CLAUSE_BREAK, public[:evidence.start()])[-1]
                    if negated:
                        context = prefix + re.split(_CLAUSE_BREAK, public[evidence.start():])[0]
                        supported = _size_negated(prefix) and not re.search(
                            _UNKNOWN + r"|是否|如果|若", context,
                        )
                    else:
                        supported = _positive_support(evidence.group(), public)
                    if supported:
                        break
                if not supported:
                    return True
    return False


def _positive_support(phrase: str, evidence: str) -> bool:
    """A matching phrase in a negated/unknown clause is not positive evidence."""
    for clause in re.split(_CLAUSE_BREAK, evidence):
        if phrase.lower() not in clause.lower():
            continue
        if not re.search(
            _UNKNOWN + r"|不支持|不具备|不含|不带|不是|并非|不静音|"
            r"(?:非|无)(?:此|该|任何|相关)?(?:功能|支持|静音|防水|降噪|蓝牙)",
            clause,
        ):
            return True
    return False


def _money_supported(
    text: str,
    match: re.Match[str],
    evidence: Mapping[str, object],
    constraints: Mapping[str, JsonValue],
) -> bool:
    amount = Decimal(match.group(1)) * 100
    before, after = text[: match.start()], text[match.end() :]
    if re.search(r"(?:你的|用户的)?预算(?:上限)?(?:为|是|在|控制在|不超过)?\s*$", before):
        return constraints.get("currency") == "CNY" and constraints.get("max_price_minor") == amount
    if (re.search(r'(?:每件|单件|每款|单款)\s*$', before)
            and re.match(r'\s*(?:以内|以下|之内|内)', after)
            and re.search(r'按|依据|根据|条件|要求', before)):
        # Restating the current per-item condition requires that exact budget,
        # not merely a weaker price bound that these products happen to satisfy.
        price = evidence.get('price_minor')
        return (constraints.get('currency') == evidence.get('currency') == 'CNY'
                and constraints.get('max_price_minor') == amount
                and type(price) is int and price <= amount)
    budget_suffix = re.match(r"\s*(?:的)?(?:预算|上限|限价|限额)", after)
    if budget_suffix and (
        not re.match(r"(?:以内|之内|内)|(?=$|[，,。；;！？!?\s])", after[budget_suffix.end():])
        or constraints.get("currency") != "CNY"
        or constraints.get("max_price_minor") != amount
        or re.search(r"(?:不在|不符合)(?:每件|单件|的|\s)*$", before)
    ):
        return False
    price = evidence.get("price_minor")
    if evidence.get("currency") != "CNY" or type(price) is not int:
        return False
    if re.search(r"(?:不超过|不高于|至多|最多)\s*$", before) or re.match(
        r"\s*(?:以内|以下|之内|内)", after
    ):
        return price <= amount
    if re.search(r"(?:不低于|不少于|至少)\s*$", before) or re.match(r"\s*(?:以上|起)", after):
        return price >= amount
    if re.search(r"(?:低于|少于|小于|不到)\s*$", before):
        return price < amount
    if re.search(r"(?:高于|超过|大于)\s*$", before):
        return price > amount
    return price <= amount if budget_suffix else price == amount


def _unsafe_claims(
    text: str,
    evidence: Mapping[str, object],
    constraints: Mapping[str, JsonValue],
    *,
    subject_names: tuple[str, ...] = (),
) -> bool:
    """Conservative checks, not semantic proof: free_text_support stays unverified."""
    public_text = " ".join(str(evidence.get(k, "")) for k in ("name", "description"))
    for match in re.finditer(_ATTRIBUTES, text, re.I):
        if inside_product_name(text, match.start(), match.end(), subject_names):
            continue
        phrase = match.group(1) or match.group(0)
        if (re.fullmatch(r'蓝牙|Bluetooth|无线|有线', phrase, re.I)
                and not (phrase == '无线' and text[match.end():].startswith('充电'))):
            # Connection synonyms and their polarity are checked before generic
            # unknown clauses; battery and unrelated charging are not evidence.
            if unsupported_connection_use(text, [dict(evidence)]):
                return True
            continue
        if match.group(1) is not None and re.fullmatch(
            r"(?:语音)?通话(?:功能|能力|性能|效果)?|专注(?:能力|效果)?", phrase,
        ):
            if _unsupported_capability_use(text, [dict(evidence)]):
                return True
            continue
        if re.fullmatch(
            r"兼容(?:性|版本|机型|情况)?(?:当时|目前|当前)?"
            r"(?:没有|尚未|未)(?:提供|说明|标注)", phrase,
        ):
            # Only this property absence is exempt; numeric and other attribute
            # claims in the same clause still undergo their normal checks.
            continue
        if re.fullmatch(r"(?:主动)?降噪(?:功能)?", phrase):
            phrase_start = match.start(1) if match.group(1) is not None else match.start()
            noise_start = phrase_start + phrase.index("降噪")
            noise_end = noise_start + len("降噪")
            prefix = re.search(
                r"(?:不支持|未支持|没有|不具备|不带|无)(?:主动)?$", text[:noise_start],
            )
            if prefix and re.search(r"(?:不是|并非|未必)$", text[:prefix.start()]):
                return True
            positive_prefix = prefix is None and bool(re.search(
                r"(?:支持|具备|配备|带有)(?:主动)?$", text[:noise_start],
            ))
            suffix = re.match(
                r"(?:一项|功能|支持情况|规格)?\s*(?:已)?(?:明确)?"
                r"(?:标注|标记|注明|记录|显示|列)?"
                r"(?:为|是|:|：)?\s*(?:明确)?[‘“\"']?"
                r"(?P<state>不支持|未支持|不具备|不带|没有|否|false|关闭|"
                r"支持|具备|是|true|开启)",
                text[noise_end:], re.I,
            )
            prefix_state = False if prefix is not None else True if positive_prefix else None
            suffix_state = (
                suffix.group('state').casefold() in {'支持', '具备', '是', 'true', '开启'}
                if suffix is not None else None
            )
            if (prefix_state is not None and suffix_state is not None
                    and prefix_state != suffix_state):
                return True
            negated_need = re.search(
                r"(?:不需要|无需|不要求)(?:主动)?$", text[:noise_start],
            )
            if negated_need:
                if re.search(r"(?:不是|并非|未必|没有|不)\s*$", text[:negated_need.start()]):
                    return True
                if prefix_state is None and suffix_state is None:
                    # A negated need is not a capability claim. Exempt this
                    # property only; other attributes and numbers still apply.
                    continue
            state = (suffix_state if suffix_state is not None else
                     prefix_state if prefix_state is not None else True)
            known = evidence.get("specifications.noise_cancelling")
            if type(known) is bool:
                if known != state:
                    return True
                continue
            if state is False:
                return True
        if not _positive_support(phrase, public_text):
            return True
    for match in re.finditer(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s*(元|块|人民币|小时|克|毫安|mAh|Hz|dB|%|kg|g\b|h\b)",
        text,
        re.I,
    ):
        amount, unit = Decimal(match.group(1)), match.group(2).lower()
        field = {
            "小时": "battery_hours",
            "h": "battery_hours",
            "克": "weight_g",
            "g": "weight_g",
            "kg": "weight_g",
        }.get(unit)
        if unit in {"元", "块", "人民币"}:
            if not _money_supported(text, match, evidence, constraints):
                return True
        elif field:
            expected = amount * (1000 if unit == "kg" else 1)
            label = r"续航" if field == "battery_hours" else r"重量|净重|重"
            attributed = re.findall(
                r"(?:"
                + label
                + r")(?:约|为|是|达到|可达|长达|最长|仅|\s){0,5}"
                + re.escape(match.group(0)),
                public_text,
            )
            if evidence.get("specifications." + field) != expected and not any(
                _positive_support(phrase, public_text) for phrase in attributed
            ):
                return True
        elif not _positive_support(match.group(0), public_text):
            return True
    return False


def _unsupported_price_order(text: str, subjects: list[dict[str, object]]) -> bool:
    cheaper, dearer = r'(?:便宜|低价|廉价|低)', r'(?:昂贵|高价|贵|高)'
    ascending = r'(?:从|由)?' + cheaper + r'(?:到|至)' + dearer
    descending_direction = r'(?:从|由)?' + dearer + r'(?:到|至)' + cheaper
    pattern = (
        r"(?:价格|价位|售价)(?:依次|整体|已|是|为|按|按照|顺序|排序|排列|的|\s){0,4}"
        + r'(?:(?P<ascending>' + ascending + r'|升序)|'
        + r'(?P<descending>' + descending_direction + r'|降序))'
    )
    for match in re.finditer(pattern, text):
        values = [subject.get("price_minor") for subject in subjects]
        currencies = {str(subject.get("currency", "")) for subject in subjects}
        if (len(values) < 2 or any(type(value) is not int for value in values)
                or len(currencies) != 1 or not re.fullmatch(r"[A-Z]{3}", next(iter(currencies)))):
            return True
        prices = [cast(int, value) for value in values]
        descending = match.group('descending') is not None
        ordered = prices == sorted(prices, reverse=descending)
        negation = re.search(
            r"(?:(?:不是|并非|没有|未|不)(?:按照|按|以)?\s*)+$", text[:match.start()],
        )
        if negation and len(re.findall(r"不是|并非|没有|未|不", negation.group())) > 1:
            return True
        negated = negation is not None
        if ordered is negated:
            return True
    return False


def _mentioned_subjects(text: str, subjects: list[dict[str, object]]) -> list[dict[str, object]]:
    named = [s for s in subjects if str(s.get("name", "")) and str(s["name"]) in text]
    if named:
        return named
    categories = [word for word in (*_CATEGORIES, "支架") if word in text]
    return [s for s in subjects if any(word in str(s.get("name", "")) for word in categories)]


def _subject_aliases(subjects: list[dict[str, object]]) -> dict[str, str]:
    aliases = {}
    for word in _CATEGORIES:
        matches = [str(s["name"]) for s in subjects if word in str(s.get("name", ""))]
        if len(matches) == 1 and matches[0] != word:
            aliases[word] = matches[0]
    return aliases


def _unproven_uniqueness(text: str) -> bool:
    for clause in re.split(_CLAUSE_BREAK, text):
        for match in re.finditer(r"唯一", clause):
            prefix = clause[:match.start()]
            denial = re.search(
                r"(?:并非|不是|不代表|不能(?:据此)?(?:说明|证明|断言)|"
                r"无法(?:说明|证明|断言)|没有(?:足够)?依据)[^，。；,;]{0,25}$", prefix,
            )
            if denial is None or (
                denial.group().startswith(("并非", "不是"))
                and re.search(r"并非|不是|不", denial.group()[2:])
            ):
                return True
    return False


def _unproven_catalog_exhaustion(text: str, names: tuple[str, ...]) -> bool:
    """A selected/query shortlist cannot establish a positive whole-catalog count."""
    pattern = (
        r'(?:商品目录|目录|全店|本店|店内|商品库|全库|全部(?:在售)?商品)'
        r'[^，,。；;！？!?\n]{0,45}?'
        r'(?P<only>只有|仅有|只剩|仅剩|就是|就|总共|一共|合计|总计|共)'
        r'(?:有|的)?(?:这|那)?\s*'
        r'[一二三四五六七八九十两0-9]+\s*(?:款|件|种)(?:商品)?'
    )
    denial = (r'并非|不是|未必|不一定|不代表|不意味着|'
              r'不能(?:据此)?(?:说明|证明|断言|认定|说)|'
              r'无法(?:说明|证明|断言|认定)|没有(?:足够)?依据')
    for sentence in re.split(r'[。；;！？!?\n]', text):
        for match in re.finditer(pattern, sentence):
            if inside_product_name(sentence, match.start(), match.end(), names):
                continue
            if re.search(r'(?:候选|搜索结果|查询结果|筛选结果)$', sentence[:match.start()]):
                continue
            prefix = re.split(r'[，,]|但是|不过|然而|但', sentence[:match.start('only')])[-1]
            denied = re.search(r'(?:' + denial + r')[^，,]{0,30}$', prefix)
            if denied and len(re.findall(denial, denied.group())) == 1:
                continue
            if re.search(r'(?:可能|也许|或许|是否)\s*$', prefix):
                continue
            if re.match(
                r'[\u201d\u2019"]?\s*[，,]?\s*'
                r'(?:的|这种|这样的|这个|该)?(?:说法|判断|结论|断言|表述)?'
                r'(?:没有(?:足够)?依据|并?不准确|并?不成立|无法证明|不能成立)',
                sentence[match.end():],
            ):
                continue
            return True
    return False


_CAPABILITY_NEGATIVE = r"(?:不支持|不具备|不能用于|无法用于)(?:语音)?"
_MISSING_MEASUREMENTS = (
    r"(?:尚|仍|暂)?无(?:公开|可核验|可核实)?(?:的)?(?:评测|实测|测量|测试)(?:数据|资料|结果|报告)"
)
_CAPABILITY_UNCERTAIN = r"未知|不详|尚未|未提供|未说明|未标注|无法确认|不能确认|无法判断|不能判断"


def _capability_state(subject: dict[str, object], feature: str) -> int:
    public = " ".join(str(subject.get(k, "")) for k in ("name", "description"))
    if any(re.search(_CAPABILITY_NEGATIVE + feature, clause)
           and not re.search(_CAPABILITY_UNCERTAIN + r"|并非|不是", clause)
           for clause in re.split(_CLAUSE_BREAK, public)):
        return -1
    return 1 if _positive_support(feature, public) else 0


def _positive_capability_guarantee(clause: str) -> bool:
    for guarantee in re.finditer(r"保证|确保|一定|必然|必定", clause):
        prefix = clause[:guarantee.start()]
        denial = re.search(
            r"(?:不|不能|无法|不会|不可以|不是|并非)(?:据此|由此|因此|直接|就|作|作出|予)?\s*$",
            prefix,
        )
        if denial is None or re.search(r"(?:不是|并非)\s*$", prefix[:denial.start()]):
            return True
    return False


def _unsupported_capability_use(text: str, subjects: list[dict[str, object]]) -> bool:
    active = subjects
    for sentence in re.split(r"[。；;！？!?\n]", text):
        last_feature = False
        clauses = re.split(_CLAUSE_BREAK, sentence)
        for index, clause in enumerate(clauses):
            active = _mentioned_subjects(clause, subjects) or active
            mentions = list(re.finditer(r"通话|专注|隔音", clause))
            if (mentions or last_feature) and _positive_capability_guarantee(clause):
                return True
            for mention in mentions:
                last_feature = True
                feature = mention.group()
                targets = active
                if re.search(r"如果|若|如需|需要|希望", clause):
                    # A requirement belongs to the following choice, rather than
                    # borrowing a previous product's capability evidence.
                    tail = "，".join(clauses[index:])
                    choice = re.search(r"(?:推荐|考虑|选择|保留|可选)([^，,]{1,100})", tail)
                    if choice:
                        targets = _mentioned_subjects(choice.group(1), subjects) or active
                prefix = re.sub(r"\s+", "", clause[:mention.start()])
                suffix = re.sub(r"\s+", "", clause[mention.end():])
                absence = (r'(?:尚未提供|未提供|没有提供|未知|不详|无法确认|不能保证|'
                           + _MISSING_MEASUREMENTS + r')')
                coordinated = re.match(
                    r'(?P<property>功能|能力|性能|效果|质量|表现|清晰度)?'
                    r'(?:(?:与|和|及|、)(?:(?:麦克风)?(?:通话|专注|隔音)'
                    r'(?:功能|能力|性能|效果|质量|表现|清晰度)?|'
                    r'(?:佩戴)?舒适(?:度|性)?(?:评测|测评)?))+'
                    r'(?:均|都)?(?P<absence>' + absence + r')$', suffix,
                )
                if (feature == '隔音' and not suffix and re.match(r'\s*(?:如果|若)', clause)
                        and re.search(r'(?:需要|要求)$', prefix)):
                    following = clauses[index + 1].strip() if index + 1 < len(clauses) else ''
                    if (re.fullmatch(r'(?:这款|该款|它)(?:可能|也许)(?:不合适|不适合)', following)
                            or re.fullmatch(
                                r'(?:需|需要|应|应该|建议)(?:先|再)?(?:核对|确认|了解|核实)'
                                r'隔音(?:效果|性能|表现)?', following,
                            )):
                        continue
                for subject in subjects:
                    prefix = prefix.replace(str(subject.get("name", "")), "")
                if re.search(r"(?:不需要|无需|不要求)(?:语音)?$", prefix):
                    continue
                states = [_capability_state(subject, feature) for subject in targets]
                uncertain = bool(re.search(
                    r"(?:不保证|不会保证|未提供|尚未提供|没有提供|未说明|未标注|不清楚|不知道|"
                    r"(?:需|需要|应|应该|建议)(?:先|再)?(?:核对|确认|了解|核实)|"
                    r"无法(?:据此|由此)?(?:确认|判断|保证)|不能(?:据此|由此)?(?:确认|判断|保证)|"
                    r"没有(?:资料|依据)(?:证明|说明)?|" + _MISSING_MEASUREMENTS
                    + r"(?:证明|说明|表明)?)"
                    r"(?:是否|能否|它|其|该|有无|支持|具备|可以|可|能够|能|关于)*$", prefix,
                ) or re.match(
                    r"(?:功能|性能|效果|能力|质量|表现|资料|信息|清晰度)?(?:当时|目前)?"
                    r"(?:尚未提供|未提供|没有提供|未知|不详|无法确认|不能保证|"
                    + _MISSING_MEASUREMENTS + r"(?=$|[，,。；;！？!?\s]))", suffix,
                ) or coordinated)
                if uncertain:
                    # Quality belongs to this feature's own property. An unknown
                    # comfort assessment cannot hide a known function's existence.
                    quality = bool(re.match(r"性能|效果|质量|表现|清晰", suffix))
                    if not quality and any(states):
                        return True
                    continue
                isolation_quality = re.match(
                    r'(?:效果|表现|性能)?(?:很|较|相对)?(?:有限|不足|一般|好|良好|出色|优秀|强|弱)',
                    suffix,
                ) if feature == '隔音' else None
                if isolation_quality and any(not _positive_support(
                    feature + isolation_quality.group(), ' '.join(
                        str(subject.get(key, '')) for key in ('name', 'description')),
                ) for subject in targets):
                    return True
                negative = bool(re.search(_CAPABILITY_NEGATIVE + r"$", prefix)
                                or re.match(r"(?:功能)?(?:不支持|不具备)", suffix))
                if negative and re.search(r"(?:并非|不是)" + _CAPABILITY_NEGATIVE + r"$", prefix):
                    negative = False
                if not states or any(state != (-1 if negative else 1) for state in states):
                    return True
    return False


def _unsupported_ear_fit(text: str, subjects: list[dict[str, object]]) -> bool:
    """A category or ANC flag does not establish an unenclosed-ear fit."""
    fit = r'不会包住耳朵|不包耳|不包覆耳朵|耳朵不会被包住'
    for sentence in re.split(r'[。；;！？!?\n]', text):
        direct = False
        for clause in re.split(r'[，,]|但是|不过|然而|但', sentence):
            for match in re.finditer(
                r'(?:这款|该款|此款|它)[^，,]{0,16}?(?P<fit>' + fit + r')', clause,
            ):
                before = clause[:match.start('fit')]
                if re.search(r'(?:是否|会不会|能否|无法确认|不能确认)\s*$', before):
                    continue
                if re.match(r'(?:的(?:情况|表现))?(?:尚未提供|未知|不详|需核对)',
                            clause[match.end():]):
                    continue
                direct = True
        requirement = bool(re.search(
            r'(?:不希望|不想|不愿|不要)[^，,]{0,10}(?:耳朵(?:被)?包住|包耳)', sentence,
        ))
        suitability = False
        for choice in re.finditer(
            r'(?:这款|该款|此款|它)[^，,]{0,18}?(?:可考虑|可以考虑|可选|推荐|适合|合适|满足|符合)|'
            r'(?:可考虑|可以考虑|可选|推荐|选用)\s*(?:这款|该款|此款|这件|它)',
            sentence,
        ):
            prefix = re.split(r'[，,]', sentence[:choice.start()])[-1]
            denied = re.search(
                r'(?:不要|别|不能|不应|不建议|不|无法|不会)(?:直接|优先|随意|先|再|去|贸然|轻易)*\s*$',
                prefix,
            )
            if (not denied and not re.search(
                r'不适合|不合适|不宜|不能|不应|不建议|不要|不推荐', choice.group(),
            )):
                suitability = True
        if not direct and not (requirement and suitability):
            continue
        targets = _mentioned_subjects(sentence, subjects) or subjects
        if any(not any(_positive_support(phrase, ' '.join(
            str(subject.get(field, '')) for field in ('name', 'description')
        )) for phrase in ('不会包住耳朵', '不包耳', '不包覆耳朵', '耳朵不会被包住'))
               for subject in targets):
            return True
    return False


def _unsupported_text(
    text: str,
    subjects: list[dict[str, object]],
    constraints: Mapping[str, JsonValue],
    *,
    historical: bool = False,
    skip_unknown_clauses: bool = True,
) -> bool:
    if (_unsupported_attributive_size(text, subjects)
            or unsupported_connection_use(text, subjects)
            or _unproven_catalog_exhaustion(text, tuple(str(s.get('name', '')) for s in subjects))
            or (historical and _unproven_uniqueness(text))
            or (historical and unsupported_ranking_claim(
                text, tuple(str(s.get('name', '')) for s in subjects)))
            or _unsupported_capability_use(text, subjects)
            or _unsupported_ear_fit(text, subjects)):
        return True
    if _unsupported_price_order(text, subjects):
        return True
    if historical and _SELECTION_TRANSITION.search(text):
        # This snapshot grounds its current ordered choices, not a reconstructed
        # before/after action history. Replay its reasons instead of inventing that history.
        return True
    active = subjects
    for clause in re.split(_CLAUSE_BREAK, text):
        for record in re.finditer(
            r'(?:查询|查看|查阅|读取|调取|根据|依据|参考)(?:过|了)?(?:你|您)的'
            r'(?:历史|以往|过去|以前)?(?:购买|购物|使用|消费|订单)(?:历史)?记录', clause,
        ):
            if not re.search(r'(?:不|未|没有|并非|不是|不能|不应)\s*$', clause[:record.start()]):
                # Product facts cannot establish access to personal records.
                # This check does not exempt any other claim in the clause.
                return True
        catalog_absence = re.search(
            r"(?:目录|全店|本店|店内|商品库|全部商品)[^，。；,;！？!?]{0,16}"
            r"(?:没有|不存在|找不到|不包含|无此|无这)|"
            r"(?:没有|不存在|找不到|不包含)[^，。；,;！？!?]{0,16}"
            r"(?:目录|全店|本店|店内|商品库|全部商品)", clause,
        )
        if catalog_absence and not re.search(
            r"(?:不能|不足以|不)(?:据此)?(?:说明|证明|代表|意味)",
            clause[:catalog_absence.start()],
        ):
            return True
        clause = re.sub(
            r"不(?:做|作出|作|进行)(?:关于|对)?(?:护眼|护腰|静音|防水|兼容)(?:效果)?"
            r"(?:判断|承诺|保证)",
            "",
            clause,
        )
        # Resolve explicit identity before unknown wording can skip claim checks.
        named = _mentioned_subjects(clause, subjects)
        ordinal = re.search(r"第\s*([一二三四五六七八九十0-9]+)\s*(?:款|件|个)", clause)
        if ordinal and (historical or len(subjects) > 1) and not inside_product_name(
            clause,ordinal.start(),ordinal.end(),tuple(str(s['name']) for s in subjects),
        ):
            from ecommerce_agent.agent.runtime.interaction import ordinal_index

            index = ordinal_index(ordinal.group(1))
            if index is None or index >= len(subjects):
                return True
            named = [subjects[index]]
        if named:
            active = named
        for stock in re.finditer(
            r'(?:库存|现货|可用量|有货|剩余|还剩)(?:为|有|是|各|:|：|约|\s)*(\d+)', clause,
        ):
            if inside_product_name(clause, stock.start(), stock.end(),
                                   tuple(str(subject.get('name', '')) for subject in subjects)):
                continue
            if any(type(subject.get('available')) is not int
                   or subject['available'] != int(stock.group(1)) for subject in active):
                return True
        if any(_missing_public_labels(clause, subject) for subject in active):
            return True
        if any(known_numeric_absence(clause, subject) for subject in active):
            return True
        if _MISSING_NOISE.search(clause):
            named_noise = named or [
                s
                for s in subjects
                if any(word in clause and word in str(s.get("name", "")) for word in _CATEGORIES)
            ]
            noise_subjects = named_noise or active
            if noise_subjects and any(
                type(s.get("specifications.noise_cancelling")) is bool for s in noise_subjects
            ):
                return True
            clause = _MISSING_NOISE.sub("", clause)
        if skip_unknown_clauses and re.search(_UNKNOWN, clause):
            continue
        # Conditional advice can still ascribe an unsupported physical property.
        if any(_unsupported_physical_claim(clause, subject) for subject in active):
            return True
        excluded = re.fullmatch(
            r"\s*(?:已|已经)?(?:按你的要求|按要求)?(?:排除|不推荐)\s*(.+?)\s*", clause
        )
        if excluded:
            terms = [
                term.strip().removesuffix("了")
                for term in re.split(r"以及|和|、|及|与", excluded.group(1))
            ]
            required = constraints.get("exclude_terms", ())
            if (
                not isinstance(required, (list, tuple))
                or not terms
                or any(
                    not term
                    or term not in required
                    or any(
                        term in str(s.get("name", "")) + " " + str(s.get("description", ""))
                        for s in subjects
                    )
                    for term in terms
                )
            ):
                return True
            continue
        if re.match(r"\s*(?:如果|若|是否|你更看重|你希望|你需要)", clause) and not re.search(
            r"可选|选择这|推荐这|这款|它(?:能|可|有|支持)|商品(?:能|有)", clause
        ):
            continue
        if historical and re.search(
            r"(?:目前|现在|当前|最新|实时).{0,10}(?:售价|价格|库存|现货|有货)", clause
        ):
            return True
        # User preferences cannot be inferred from product marketing or past model prose.
        if re.search(r"你.*(?:喜欢|偏爱|习惯|喜好|偏好|明确说过)", clause) and not re.search(
            r"(?:不按|不依据|不根据|而非|并非|未按|未依据|不是).*你", clause
        ):
            return True
        prices = re.search(r"价格(?:依次|分别)(?:为|是)?\s*([\d.元人民币块／/、和\s]+)$", clause)
        if prices:
            amounts = [Decimal(v) for v in re.findall(r"\d+(?:\.\d+)?", prices.group(1))]
            if len(amounts) != len(subjects) or any(
                s.get("currency") != "CNY" or s.get("price_minor") != value * 100
                for s, value in zip(subjects, amounts, strict=True)
            ):
                return True
            continue
        for label, value in (("办公", "office"), ("通勤", "commute"), ("游戏", "gaming")):
            if (
                historical
                and constraints.get("use_case") != value
                and re.search(r"你(?:的|主要|平时|经常|需要|用来).{0,8}" + label, clause)
            ):
                return True
        categories = [word for word in _CATEGORIES if word in clause]
        if categories and not named:
            named = [
                s for s in subjects if any(word in str(s.get("name", "")) for word in categories)
            ]
            if not named:
                return True
        if named:
            active = named
        elif re.search(r"均|都|每款|全部", clause):
            active = subjects
        names = tuple(str(s.get("name", "")) for s in subjects)
        if any(_unsafe_claims(clause, subject, constraints, subject_names=names)
               for subject in active):
            return True
    return False


def _saved_subjects(
    previous: TaskOutcome,
    presentation: Presentation | None = None,
) -> list[dict[str, object]]:
    if previous.outcome != "verified" or (presentation and presentation.truncated):
        return []
    identities = [r.product_id for r in previous.recommendations]
    if len(set(identities)) != len(identities):
        return []
    cards: dict[UUID, ProductData] = {}
    for block in presentation.blocks if presentation else ():
        if isinstance(block, ProductSearchBlock):
            for product in block.data.items:
                if product.product_id not in identities:
                    continue
                if product.product_id in cards and cards[product.product_id] != product:
                    return []
                cards[product.product_id] = product
    subjects: list[dict[str, object]] = []
    for recommendation in previous.recommendations:
        references = {
            (r.tool_call_id, r.path.removeprefix("output.")) for r in recommendation.fact_refs
        }
        supporting = [f for f in previous.facts if (f.tool_call_id, f.path) in references]
        if {(f.tool_call_id, f.path) for f in supporting} != references or any(
            f.product_id not in {None, recommendation.product_id} for f in supporting
        ):
            return []
        names = {f.subject for f in supporting if f.subject}
        card = cards.get(recommendation.product_id)
        if card is not None:
            names.add(card.name)
        if len(names) != 1:
            return []
        name = next(iter(names))
        subject: dict[str, object] = {"name": name}
        prefixes = {
            (call_id, path.rsplit(".", 1)[0].removesuffix(".specifications") if "." in path else "")
            for call_id, path in references
        }
        for fact in previous.facts:
            prefix = (
                fact.path.rsplit(".", 1)[0].removesuffix(".specifications")
                if "." in fact.path
                else ""
            )
            if fact.product_id == recommendation.product_id or (
                fact.product_id is None
                and fact.subject == name
                and (fact.tool_call_id, prefix) in prefixes
            ):
                field = fact.path.rsplit(".", 1)[-1]
                subject[
                    ("specifications." if ".specifications." in "." + fact.path else "") + field
                ] = fact.value
        if card is not None:
            supplemental: dict[str, object] = {
                "name": card.name,
                "price_minor": card.price_minor,
                "currency": card.currency,
            }
            if card.specifications.source:
                supplemental.update(
                    {
                        "specifications." + key: value
                        for key, value in card.specifications.model_dump().items()
                        if value is not None
                    }
                )
            for key, value in supplemental.items():
                if key in subject and subject[key] != value:
                    return []
                subject[key] = value
        subjects.append(subject)
    return subjects


def _history_indices(message: str, count: int) -> list[int] | None:
    from ecommerce_agent.agent.runtime.interaction import ordinal_index

    ordinals = re.findall(r"第\s*([一二三四五六七八九十两0-9]+)\s*(?:款|件|个)", message)
    if not ordinals:
        return list(range(count))
    indices = {ordinal_index(raw.replace("两", "二")) for raw in ordinals}
    if len(indices) != 1:
        return None
    index = next(iter(indices))
    return [index] if index is not None and 0 <= index < count else None


def can_replay_shopping_explanation(previous: Presentation | None, message: str) -> bool:
    saved = previous_outcome(previous)
    # A malformed structured response still has a complete verified source to
    # replay. Background positional language cannot make that evidence disappear.
    return bool(saved is not None and _saved_subjects(saved, previous))


def _cited_purpose_reason(
    recommendation: Recommendation, subject: dict[str, object], facts: list[TaskFact],
    constraints: Mapping[str, JsonValue],
) -> str | None:
    """A failure-only explanation; neither price nor a category proves a purpose."""
    use = constraints.get('use_case') or constraints.get('preferred_use_case')
    labels = {'office': '办公', 'home': '居家', 'commute': '通勤',
              'sport': '运动', 'travel': '旅行', 'gaming': '游戏'}
    if not isinstance(use, str) or use not in labels:
        return None
    if (not isinstance(subject.get('name'), str) or not subject['name']
            or type(subject.get('price_minor')) is not int
            or int(str(subject['price_minor'])) < 0
            or not isinstance(subject.get('currency'), str)
            or not re.fullmatch(r'[A-Z]{3}', str(subject['currency']))
            or type(subject.get('available')) is not int or int(str(subject['available'])) < 1):
        return None
    refs = {(r.tool_call_id, r.path.removeprefix('output.')) for r in recommendation.fact_refs}
    supporting = [fact for fact in facts if (fact.tool_call_id, fact.path) in refs
                  and fact.product_id == recommendation.product_id]
    if {(fact.tool_call_id, fact.path) for fact in supporting} != refs:
        return None
    terms = ('办公', '桌面', '工作', '书写', '文档') if use == 'office' else (labels[use],)
    description = next((fact.value for fact in supporting
                        if fact.path.endswith('.description') and isinstance(fact.value, str)
                        and any(_positive_support(term, fact.value) for term in terms)), None)
    cited_use = bool(subject.get('specifications.source')) and any(
        (re.search(r'\.specifications\.use_cases\.\d+$', fact.path) and fact.value == use)
        or (fact.path.endswith('.specifications.use_cases')
            and isinstance(fact.value, (tuple, list)) and use in fact.value)
        for fact in supporting
    )
    if description is None and not cited_use:
        return None
    purpose = ('所引公开介绍为「' + description + '」' if description is not None
               else '所引公开用途包含' + labels[use])
    lines = [f'针对{labels[use]}用途，{purpose}。']
    for fact in supporting:
        field = fact.path.rsplit('.', 1)[-1]
        if field in {'weight_g', 'battery_hours'} and type(fact.value) is int:
            label, unit = ('重量', '克') if field == 'weight_g' else ('续航', '小时')
            lines.append(f'所引演示规格为{label}{fact.value}{unit}。')
        elif field == 'noise_cancelling' and type(fact.value) is bool:
            lines.append('所引演示规格标注' + ('支持降噪。' if fact.value else '不支持降噪。'))
    return ''.join(lines)


def _cited_constraint_reason(
    recommendation: Recommendation, facts: list[TaskFact], constraints: Mapping[str, JsonValue],
) -> str | None:
    """Use only cited, source-checked values for explicitly requested hard constraints."""
    if any(constraints.get(key) for key in ("use_case", "preferred_use_case", "required_features")):
        return None
    refs = {
        (ref.tool_call_id, ref.path.removeprefix("output.")) for ref in recommendation.fact_refs
    }
    budget = any(
        type(constraints.get(key)) is int for key in ("min_price_minor", "max_price_minor")
    )
    lines: list[str] = []
    for fact in facts:
        if (fact.product_id != recommendation.product_id
                or (fact.tool_call_id, fact.path) not in refs):
            continue
        field, value = fact.path.rsplit(".", 1)[-1], fact.value
        if (field == "price_minor" and type(value) is int
                and budget and constraints.get("currency") == "CNY"):
            lines.append(f"当前售价为{Decimal(value) / 100:.2f}元。")
        elif field == "weight_g" and type(value) is int and "max_weight_g" in constraints:
            lines.append(f"公开规格标注重量为{value}克。")
        elif field == "battery_hours" and type(value) is int and "min_battery_hours" in constraints:
            lines.append(f"公开规格标注续航为{value}小时。")
        elif (field == "noise_cancelling" and type(value) is bool
              and value is constraints.get("noise_cancelling")):
            lines.append("公开规格标注" + ("支持降噪。" if value else "不支持降噪。"))
        elif (field == "wearing_style" and value == constraints.get("wearing_style")
              and isinstance(value, str) and (label := {
                "over_ear": "头戴式", "in_ear": "入耳式", "on_ear": "贴耳式",
            }.get(value))):
            lines.append(f"公开规格标注为{label}。")
    return "".join(dict.fromkeys(lines)) or None


def _historical_replay(
    previous: TaskOutcome,
    subjects: list[dict[str, object]],
    indices: list[int],
    constraints: Mapping[str, JsonValue],
    issues: list[str],
) -> tuple[str, TaskOutcomeBlock]:
    summary = "以下回放上次记录的推荐依据，不代表对当前需求的新推荐。"
    recommendations = list(previous.recommendations)
    unsupported_saved = [index for index, item in enumerate(recommendations)
                         if unsupported_connection_use(item.reason, [subjects[index]])]
    if unsupported_saved:
        # A saved verified label cannot turn an old unsupported claim into evidence.
        # Keep its source and ordered IDs, repairing only the displayed explanation.
        purposes = [_cited_purpose_reason(item, subjects[index], list(previous.facts),
                                         previous.constraints)
                    for index, item in enumerate(recommendations)]
        if any(purpose is None for purpose in purposes):
            return _unknown(['此前推荐的连接依据不足，且缺少逐件用途引用，不能重放旧理由。'],
                            'explain_recommendation', constraints, previous.preference_fields)
        for index in unsupported_saved:
            if connection_state(subjects[index]) != 0:
                return _unknown(['此前推荐理由与连接资料无法一致核对，不能重放旧理由。'],
                                'explain_recommendation', constraints, previous.preference_fields)
            reason = (purposes[index] or '') + '具体连接方式仍需核对，无法确认免线缆使用。'
            if _unsupported_text(reason, [subjects[index]], previous.constraints):
                return _unknown(['此前推荐理由缺少可核实的连接说明。'],
                                'explain_recommendation', constraints, previous.preference_fields)
            recommendations[index] = recommendations[index].model_copy(update={'reason': reason})
        summary = '此前部分推荐理由的连接依据不足；以下按原顺序说明可核实用途、规格与缺失资料。'
        issues = [summary, *issues]
    lines = [summary]
    operation = verified_operation(previous)
    if operation is not None and len(indices) > 1 and len(indices) == len(previous.recommendations):
        lines.append(arrangement_overview(operation))
    if dict(constraints) != previous.constraints:
        lines.append("当前要求与上次不同，下面保留当时的依据，不把它当作新条件下的结论。")
    if any('缺少被替换商品' in issue for issue in issues):
        lines.append('现有记录缺少被替换商品当时的公开资料，无法核实换前用途；'
                     '以下保留完整当前清单及其可核实依据。')
    if any("唯一" in issue for issue in issues):
        lines.append("上次保存的是已选商品，不能据此断言它在全部候选中唯一符合办公用途。")
    elif constraints.get("use_case", previous.constraints.get("use_case")) == "office" and any(
        "office" not in cast(tuple[str, ...], subject.get("specifications.use_cases", ()))
        and not re.search(
            r"办公|桌面工作|文档|书写|表格|工作桌", str(subject.get("description", ""))
        )
        for subject in subjects
    ):
        lines.append("上次记录中的价格和库存等资料，本身不足以证明商品适合当前办公用途。")
    for index in indices:
        recommendation = recommendations[index]
        explanation = ('本轮按上次保存资料核实：' + recommendation.reason
                       if index in unsupported_saved else
                       '上次的理由是「' + recommendation.reason + '」')
        lines.append(f"{index + 1}. **{subjects[index]['name']}**：{explanation}")
    text = "\n\n".join(lines)
    return text, TaskOutcomeBlock(
        data=previous.model_copy(
            update={
                "intent": "explain_recommendation",
                "constraints": dict(constraints),
                "summary": summary,
                "next_question": None,
                "selected_product_id": None,
                "answer_origin": "fallback",
                "recommendations": tuple(recommendations),
                "recommendation_reasons": tuple(item.reason for item in recommendations[:8]),
                "recommendation_operation": verified_operation(previous),
                "issues": tuple(issue[:500] for issue in issues[:20]),
            }
        )
    )


def _unknown(
    issues: list[str],
    intent: TurnIntent,
    constraints: Mapping[str, JsonValue],
    preferences: tuple[str, ...],
    draft: str | None = None,
    *,
    missing_selection: bool = False,
    invalid_structure: bool = False,
) -> tuple[str, TaskOutcomeBlock]:
    text = "这次还没有足够依据给出符合条件的推荐。我会保留你的要求，缺少的商品规格需要进一步核对。"
    if invalid_structure:
        text = ("这次未能完成推荐：回答未能完整对应商品和逐件依据。"
                "我会保留你更新后的要求；以下仅列出已核实的信息。")
    if intent == "explain_recommendation":
        text = "我还无法完整对应上次推荐的商品和依据。你想了解哪一件的推荐理由？"
    elif missing_selection:
        text = ('这次还无法确认获准替换的清单和位置。请明确要替换的商品；'
                '确认后会保留其余商品和顺序。')
    return text, TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping",
            outcome="unknown",
            intent=intent,
            answer_scope='recommendations',
            constraints=dict(constraints),
            issues=tuple(
                (issues + (["未采用的模型回答摘要：" + draft[:300]] if draft else []))[:20]
            ),
            summary=text,
            preference_fields=("use_case",) if "use_case" in preferences else (),
            answer_origin="fallback",
            clarification_fields=('selection',) if missing_selection else (),
        )
    )


def _constraint_explanation(
    constraints: Mapping[str, JsonValue], preference_fields: tuple[str, ...],
    *, intent: TurnIntent,
) -> tuple[str, TaskOutcomeBlock]:
    """Describe retained requirements without certifying a product or inventing a prior list."""
    lines = []
    required = constraints.get("required_features")
    if isinstance(required, (list, tuple)):
        for item in required[:10]:
            if isinstance(item, str) and item.strip():
                lines.append("- 待核实依据：" + re.sub(r"\s+", " ", item.strip())[:100])
    currency = constraints.get("currency", "CNY")
    for key, label in (("min_price_minor", "最低单价"), ("max_price_minor", "最高单价")):
        amount = constraints.get(key)
        if type(amount) is int:
            divisor = Decimal(1 if currency == "JPY" else 100)
            lines.append(f"- {label}：{Decimal(amount) / divisor:.2f} {currency}")
    labels = {
        "query": ("检索词", {}),
        "category": ("商品分类", {
            "digital": "数码", "home": "家居", "daily": "日用", "other": "其他",
        }),
        "currency": ("币种", {}),
        "sort_by": ("排序要求", {
            "recommended": "相关性优先", "price_asc": "价格从低到高",
            "price_desc": "价格从高到低", "weight_asc": "重量从轻到重",
            "battery_desc": "续航从长到短",
        }),
        "product_type": ("商品类型", {"headphones": "耳机", "keyboard": "键盘", "lamp": "台灯"}),
        "wearing_style": ("佩戴要求", {
            "over_ear": "头戴式", "in_ear": "入耳式", "on_ear": "贴耳式",
        }),
        "use_case": ("用途偏好" if "use_case" in preference_fields else "用途要求", {
            "office": "办公", "commute": "通勤", "sport": "运动", "travel": "旅行",
            "home": "居家", "gaming": "游戏",
        }),
        "preferred_use_case": ("用途偏好", {
            "office": "办公", "commute": "通勤", "sport": "运动", "travel": "旅行",
            "home": "居家", "gaming": "游戏",
        }),
    }
    for key, (label, values) in labels.items():
        value = constraints.get(key)
        if isinstance(value, str):
            lines.append(f"- {label}：{values.get(value, value)}")
    for key, label in (("query_terms", "检索关键词"), ("exclude_terms", "排除商品"),
                       ("excluded_wearing_styles", "排除佩戴方式")):
        values_ = constraints.get(key)
        if isinstance(values_, (list, tuple)):
            names = [re.sub(r"\s+", " ", item)[:100] for item in values_[:10]
                     if isinstance(item, str) and item]
            if names:
                lines.append(f"- {label}：" + "、".join(names))
    for key, label, unit in (("max_weight_g", "重量上限", "克"),
                             ("min_battery_hours", "最低续航", "小时")):
        value = constraints.get(key)
        if type(value) is int:
            lines.append(f"- {label}：{value}{unit}")
    noise = constraints.get("noise_cancelling")
    if type(noise) is bool:
        lines.append("- 降噪要求：" + ("支持降噪" if noise else "不支持降噪"))
    available = constraints.get("available_only")
    if type(available) is bool:
        lines.append("- 库存筛选：" + ("仅有货商品" if available else "不限于有货商品"))
    evidence_note = (
        "其中的检测报告、认证、兼容版本或性能要求，需要对应商品的明确资料；"
        "一般商品介绍不能代替这些证据。证据尚未核实，也不等于已经确认商品不支持。"
        if isinstance(required, (list, tuple)) and required
        else "这些条件仍然保留；本轮没有对具体商品作新的核验。"
    )
    text = (
        "这些是现有记录中的需求条件；本轮仅说明待核实的依据，不能据此认定某件商品已满足：\n\n"
        + "\n".join(lines)
        + "\n\n" + evidence_note
        if lines else "还没有可列出的已记录条件。请明确要核实的要求或商品。"
    )
    return text, TaskOutcomeBlock(data=TaskOutcome(
        task_mode="shopping", intent=intent, outcome="unknown" if lines else "needs_input",
        answer_scope='constraints',
        constraints=dict(constraints),
        preference_fields=("use_case",) if "use_case" in preference_fields else (),
        summary=(text if len(text) <= 1000 else
                 text[:960] + "\n（摘要已截短，完整条件见本轮回答。）"),
        clarification_fields=() if lines else ("constraints",), answer_origin="fallback",
    ))


def verify_shopping_answer(
    content: str,
    observations: tuple[ToolExecutionResult, ...],
    *,
    intent: TurnIntent,
    constraints: Mapping[str, JsonValue],
    preference_fields: tuple[str, ...] = (),
    user_message: str = "",
    previous: Presentation | None = None,
    run_id: UUID | None = None,
    answer_scope: Literal["recommendations", "constraints"] = "recommendations",
    requested_count: int | Literal["legacy"] | None = "legacy",
    count_mode: Literal["default", "specified", "unlimited"] | None = None,
    count_change_declared: bool = False,
    structured_explanation_requested: bool = False,
    selected_explanation_source: bool = False,
    user_history: tuple[str, ...] = (),
    semantic_revision: bool = False,
    complete_local_evidence: bool = False,
    unresolved_local_reference: bool = False,
    revision: RevisionPlan | None = None,
    terminal_reason_fallback: bool = False,
    on_evidence_failure: Callable[[EvidenceFailure], None] | None = None,
) -> tuple[str, TaskOutcomeBlock]:
    user_sources = (*user_history, user_message)
    if answer_scope == "constraints":
        if intent not in {"recommend", "revise_recommendation"}:
            return _unknown(
                ["answer_scope=constraints 与本轮意图冲突，不能改写解释或商品查询意图。"],
                intent, constraints, preference_fields,
            )
        return _constraint_explanation(constraints, preference_fields, intent=intent)
    previous_data = previous_outcome(previous)
    use_default_count = count_mode == "default"
    try:
        envelope = ShoppingEnvelope.model_validate_json(normalized_shopping_json(content))
        envelope = envelope.model_copy(
            update={
                "recommendations": tuple(
                    r.model_copy(update={"fact_refs": _unique_references(r.fact_refs)})
                    for r in envelope.recommendations
                )
            }
        )
    except (ValueError, ValidationError) as exc:
        details = ""
        if isinstance(exc, ValidationError):
            details = "; ".join(
                ".".join(str(part) for part in error["loc"]) + ": " + error["type"]
                for error in exc.errors(include_input=False, include_url=False)[:3]
            )
        if intent == "explain_recommendation" and previous_data is not None:
            subjects = _saved_subjects(previous_data, previous)
            indices = (list(range(len(previous_data.recommendations)))
                       if structured_explanation_requested else
                       _history_indices(user_message, len(previous_data.recommendations)))
            if subjects and indices:
                return _historical_replay(
                    previous_data,
                    subjects,
                    indices,
                    constraints,
                    [("模型解释格式未通过校验；已回放完整的上次依据。 " + details)[:500]],
                )
        return _unknown(
            [("回答需要有效JSON和有序recommendations及逐件事实引用。 " + details)[:500]],
            intent,
            constraints,
            preference_fields,
            invalid_structure=True,
        )
    if intent == "explain_recommendation":
        if previous_data is None or not previous_data.recommendations:
            return _unknown(
                ["No complete previous recommendation evidence"],
                intent,
                constraints,
                preference_fields,
            )
        subjects = _saved_subjects(previous_data, previous)
        indices = (explanation_indices(envelope.recommendations, previous_data.recommendations)
                   if structured_explanation_requested else
                   _history_indices(user_message, len(previous_data.recommendations)))
        scope_valid = indices is not None
        if structured_explanation_requested and indices is None:
            # An invalid semantic target cannot grant authority to a background
            # ordinal either. Replay the complete bound source after correction.
            indices = list(range(len(previous_data.recommendations)))
        if not subjects or indices is None:
            return _unknown(
                ["上次推荐记录不完整或商品指代不明确。"],
                intent,
                constraints,
                preference_fields,
            )
        saved_facts = {(f.tool_call_id, f.path): f.value for f in previous_data.facts}
        invalid_claim = any(
            (claim.tool_call_id, claim.path.removeprefix("output.")) not in saved_facts
            or type(saved_facts.get((claim.tool_call_id, claim.path.removeprefix("output."))))
            is not type(claim.value)
            or saved_facts.get((claim.tool_call_id, claim.path.removeprefix("output.")))
            != claim.value
            for claim in envelope.facts
        )
        saved_calls = {call_id for call_id, _ in saved_facts}
        choice_references = {
            item.product_id: {(ref.tool_call_id, ref.path.removeprefix('output.'))
                              for ref in item.fact_refs}
            for item in previous_data.recommendations
        }
        invalid_choice_refs = any(
            (ref.tool_call_id, ref.path.removeprefix('output.'))
            not in choice_references.get(item.product_id, set())
            for item in envelope.recommendations for ref in item.fact_refs
        )
        unbound_reference_source = any(
            ref.tool_call_id not in saved_calls
            for item in envelope.recommendations for ref in item.fact_refs
        )
        unproven_unique = _unproven_uniqueness(envelope.content)
        operation = verified_operation(previous_data)
        names = tuple(str(subject['name']) for subject in subjects)
        operation_content = operation_claim_text(envelope.content, operation, names)
        removed = None
        if operation is not None and operation.removed_evidence is not None:
            evidence = operation.removed_evidence
            old = TaskOutcome(task_mode='shopping', outcome='verified',
                              recommendations=(evidence.recommendation,), facts=evidence.facts)
            old_subjects = _saved_subjects(old)
            removed = old_subjects[0] if old_subjects else None
        checked_content = temporal_claim_view(operation_content, operation, subjects, removed)
        unsupported_content = (checked_content is None or _unsupported_text(
            checked_content, subjects, previous_data.constraints, historical=True,
        ))
        if (structured_explanation_requested and not selected_explanation_source
                and (unbound_reference_source or (
                    1 < len(envelope.recommendations) < len(previous_data.recommendations)
                    and (invalid_claim or unsupported_content or invalid_choice_refs)))):
            # References from outside the bound source cannot establish provenance,
            # even for a single item or the same IDs/count. Source-consistent missing
            # rows retain ordinary replay; a checked explicit source remains replayable.
            return _unknown(
                ['The requested historical subset cannot bind the latest source; '
                 'declare explanation_source_run_id from the supplied history or clarify.'],
                intent, constraints, preference_fields,
            )
        if any(unsupported_connection_use(item.reason, [subject])
               for item, subject in zip(previous_data.recommendations, subjects, strict=True)):
            return _historical_replay(previous_data, subjects, indices, constraints, [
                '此前推荐的连接适用依据不足，不能把旧理由作为已核实事实重放。',
            ])
        if (
            invalid_claim
            or checked_content is None
            or len(envelope.content) > 1000
            or unsupported_content
        ):
            return _historical_replay(
                previous_data,
                subjects,
                indices,
                constraints,
                ['缺少被替换商品的可核验历史资料，不能还原换前用途；已保留当前清单。'
                 if checked_content is None and removed is None else
                 "上次记录不能证明候选中唯一适用的断言；已回放上次依据。" if unproven_unique else
                 "未采用模型解释：包含上次记录不支持的商品承诺、数值或历史声明；已回放上次依据。"],
            )
        text = envelope.content
        explanation_summary = text
        explained = previous_data.recommendations
        if structured_explanation_requested:
            ordered = ordered_explanations(envelope.recommendations, explained, indices)
            names = tuple(str(subject['name']) for subject in subjects)
            valid = scope_valid and ordered is not None
            numeric_issues = []
            for explain_index, item in zip(indices, ordered or (), strict=False):
                known = known_numeric_absence(item.reason, subjects[explain_index])
                if known:
                    numeric_issues.append(
                        f'第{explain_index + 1}件公开规格已给出' + '、'.join(known)
                        + '；不能把已知数值与未提供的佩戴体验合列为未知。'
                    )
                difference = verified_recommendation_text(item.reason, subjects, explain_index)
                checked_reason = (explanation_claim_text(difference.text, explain_index, names)
                                  if difference is not None else None)
                if (unsupported_user_context(item.reason, user_sources)
                        or checked_reason is None or _unsupported_text(
                    checked_reason, [subjects[explain_index]], previous_data.constraints,
                    historical=True,
                )):
                    valid = False
            if not valid or ordered is None:
                return _historical_replay(previous_data, subjects, indices, constraints, [
                    '解释需在recommendations逐件提供要解释的旧product_id、reason和该choice的历史'
                    'fact_refs；不得遗漏、重复、换商品、跨商品引用或加入无依据声明。'
                    'content回答整体问题，reason按各自商品说明用途、依据和取舍。',
                    *numeric_issues[:19],
                ])
            overview = (None if unsupported_user_context(envelope.content, user_sources)
                        else explanation_overview(envelope.content, names, _CATEGORIES,
                                                  ordered_choices_verified=True))
            lines = [overview or '以下按上次推荐的顺序说明理由与取舍。']
            if operation is not None and len(indices) > 1 and len(indices) == len(explained):
                lines.append(arrangement_overview(operation))
            if dict(constraints) != previous_data.constraints:
                lines.append('当前要求与上次不同，以下解释当时的选择，不作为新条件下的推荐。')
            replacements = {item.product_id: item for item in ordered}
            explained = tuple(replacements.get(item.product_id, item) for item in explained)
            for explain_index, item in zip(indices, ordered, strict=True):
                lines.append(f"{explain_index + 1}. **{names[explain_index]}**：{item.reason}")
            text = '\n\n'.join(lines)
            explanation_summary = lines[0]
        data = previous_data.model_copy(
            update={
                "intent": intent,
                "summary": explanation_summary,
                "constraints": dict(constraints),
                "next_question": None,
                "issues": (),
                "selected_product_id": None,
                "answer_origin": "grounded",
                "recommendations": explained,
                "recommendation_operation": operation,
            }
        )
        return text, TaskOutcomeBlock(data=data)

    if envelope.recommendations and (unresolved_local_reference or (
        revision is not None and not revision.source_valid
    )):
        return _unknown([
            '局部替换引用尚未获准绑定：来源、当前列表、目标或保留要求无法一致核对。'
            '不能将该请求降级为整组重排；请澄清具体商品或停止更换。',
        ], intent, constraints, preference_fields, missing_selection=True)
    successful = [r for r in observations if isinstance(r, ToolSuccess)]
    products = _products(successful)
    if not products:
        queried = any(
            r.tool_name in {"search_products", "search_products_filtered", "compare_products"}
            and isinstance(r.output, Mapping)
            and "items" in r.output
            for r in successful
        )
        text = (
            "当前没有查到符合这些条件的商品，我会保留你的要求，不用不符合条件的商品凑数。"
            if queried
            else "这次商品查询没有成功，我还不能判断是否有符合条件的商品。你的要求会保留。"
        )
        return text, TaskOutcomeBlock(
            data=TaskOutcome(
                task_mode="shopping",
                intent=intent,
                outcome="unknown",
                constraints=dict(constraints),
                summary=text,
                answer_origin="grounded",
            )
        )
    allowed = {
        identity: row
        for identity, row in products.items()
        if _eligible(row[0], constraints, preference_fields)
        and (revision is None or revision.mode != 'replace_all'
             or UUID(identity) not in revision.original_ids)
    }
    requirements = constraints.get("required_features", ())
    if isinstance(requirements, (list, tuple)) and requirements:
        allowed = {
            identity: row
            for identity, row in allowed.items()
            if all(
                isinstance(requirement, str)
                and _positive_support(
                    requirement,
                    str(row[0].get("name", "")) + " " + str(row[0].get("description", "")),
                )
                for requirement in requirements
            )
        }
    if not envelope.recommendations:
        if envelope.outcome in {"unknown", "needs_input"}:
            if use_default_count and len(allowed) >= 3:
                return _unknown([
                    '当前完整查询已有足够合格候选。请核对本轮明确数量；若未指定，默认推荐3件。'
                    '给出有依据的有序recommendations，不增加未提出的必要条件。',
                ], intent, constraints, preference_fields)
            if semantic_revision and complete_local_evidence and intent == 'revise_recommendation':
                return _unknown([
                    '当前完整查询已有保留商品及符合现有条件的不同候选。请完成指定位置的替换，'
                    '保持其他位置与原清单长度；旧商品的类型不是新增硬条件。'
                    '若仍缺必要信息，应明确指出缺少的条件和依据。',
                ], intent, constraints, preference_fields)
            return _unknown([], intent, constraints, preference_fields)
        return _unknown(
            ["请提供有序recommendations，每件包含product_id、reason、fact_refs。"],
            intent,
            constraints,
            preference_fields,
        )
    issues: list[str] = []
    evidence_failures: set[FailureCategory] = set()
    facts: list[TaskFact] = []
    subjects = []
    seen: set[UUID] = set()
    by_id = {r.tool_call_id: r for r in successful}
    corrected_recommendations: list[Recommendation] = []
    corrections: list[str] = []
    preserved_reasons = (
        {item.product_id: item.reason for item in previous_data.recommendations}
        if intent == 'revise_recommendation' and previous_data is not None
        and (revision.replacement if revision is not None else replacement_reference(
            user_message, len(previous_data.recommendations), semantic_revision=semantic_revision,
        ))[0]
        else {}
    )
    for recommendation in envelope.recommendations:
        observed = allowed.get(str(recommendation.product_id))
        if observed is not None:
            product, result, prefix = observed
            specs = product.get("specifications")
            corrected_spec, spec_fields = _correct_known_spec_absence(
                recommendation.reason, product,
            )
            if spec_fields:
                refs = _unique_references((*recommendation.fact_refs, *(
                    FactReference(tool_call_id=result.tool_call_id, path=prefix + field)
                    for field in spec_fields
                )))
                try:
                    recommendation = Recommendation(
                        product_id=recommendation.product_id, reason=corrected_spec, fact_refs=refs,
                    )
                except ValueError:
                    return _unknown(
                        ["纠正后的规格或事实引用超出可展示范围。"],
                        intent, constraints, preference_fields,
                    )
                corrections.append("已依据有来源规格纠正笼统的缺失表述，保留其余未知项目。")
            if (
                isinstance(specs, Mapping)
                and isinstance(specs.get("source"), str)
                and specs.get("source")
                and type(specs.get("noise_cancelling")) is bool
                and _MISSING_NOISE.search(recommendation.reason)
            ):
                label = "支持降噪" if specs["noise_cancelling"] else "不支持降噪"
                ref = FactReference(
                    tool_call_id=result.tool_call_id,
                    path=prefix + "specifications.noise_cancelling",
                )
                refs = _unique_references((*recommendation.fact_refs, ref))
                if len(refs) > 40:
                    return _unknown(
                        ["无法完整保留已核对规格的引用。"], intent, constraints, preference_fields
                    )
                try:
                    recommendation = Recommendation(
                        product_id=recommendation.product_id,
                        reason=_MISSING_NOISE.sub(
                            "公开规格明确标注" + label, recommendation.reason
                        ),
                        fact_refs=refs,
                    )
                except ValueError:
                    return _unknown(
                        ["纠正后的商品说明超出可展示范围。"], intent, constraints, preference_fields
                    )
                corrections.append("已依据公开布尔规格纠正降噪未知表述，并保留对应事实引用。")
            corrected, fields = _correct_missing_public_labels(recommendation.reason, product)
            if fields:
                refs = _unique_references((*recommendation.fact_refs, *(
                    FactReference(tool_call_id=result.tool_call_id, path=prefix + field)
                    for field in fields
                )))
                try:
                    recommendation = Recommendation(
                        product_id=recommendation.product_id, reason=corrected, fact_refs=refs,
                    )
                except ValueError:
                    return _unknown(
                        ["纠正后的商品说明或事实引用超出可展示范围。"],
                        intent, constraints, preference_fields,
                    )
                corrections.append("已依据公开名称或介绍纠正笼统的资料缺失表述，并保留对应事实引用。")
        corrected_recommendations.append(recommendation)
    envelope = envelope.model_copy(update={"recommendations": tuple(corrected_recommendations)})
    previous_names = tuple(str(subject['name']) for subject in (
        _saved_subjects(previous_data, previous) if previous_data is not None else []
    ))
    current_names = {identity: str(row[0].get('name', '')) for identity, row in allowed.items()}
    ordered_subjects: list[dict[str, object]] = []
    for recommendation in envelope.recommendations:
        row = allowed.get(str(recommendation.product_id))
        subject = dict(row[0]) if row is not None else {}
        specifications = subject.get("specifications")
        if isinstance(specifications, Mapping) and specifications.get("source"):
            subject.update({"specifications." + str(k): v for k, v in specifications.items()})
        ordered_subjects.append(subject)
    difference_operands: set[tuple[int, str]] = set()
    comparison_reasons: set[int] = set()
    invalid_reasons: list[int] = []
    for recommendation_index, recommendation in enumerate(envelope.recommendations):
        identity = str(recommendation.product_id)
        if recommendation.product_id in seen or identity not in allowed:
            issues.append("推荐对象重复、未经查询或不符合当前硬条件：" + identity)
            evidence_failures.add('HARD_CONSTRAINT_OR_SELECTION')
            continue
        seen.add(recommendation.product_id)
        product, _, _ = allowed[identity]
        subject = ordered_subjects[recommendation_index]
        subjects.append(subject)
        for ref in recommendation.fact_refs:
            try:
                result = by_id[ref.tool_call_id]
                path = ref.path.removeprefix("output.")
                value = _read(result.output, path)
                entity, relative = _fact_entity(result.output, path)
                if entity != ("product_id", identity):
                    raise ValueError("Reference belongs to another product")
                latest = _read(product, relative)
                if type(latest) is not type(value) or latest != value:
                    raise ValueError("Reference is not the latest fact")
                fact = decorate_fact(
                    TaskFact(
                        tool_call_id=result.tool_call_id,
                        tool_name=result.tool_name,
                        path=path,
                        value=cast(JsonValue, value),
                        product_id=recommendation.product_id,
                    ),
                    result,
                )
                facts.append(fact)
            except (KeyError, ValueError, TypeError, IndexError) as exc:
                issues.append((f"推荐事实引用 {ref.tool_call_id}:{ref.path}: {exc}")[:500])
                evidence_failures.add('UNSUPPORTED_FACT')
        checked_reason = replacement_claim_text(
            recommendation.reason, previous=previous_data, previous_names=previous_names,
            recommendations=envelope.recommendations, names=current_names, message=user_message,
            categories=_CATEGORIES, subject_id=recommendation.product_id,
            description=str(product.get('description') or ''),
            revision=revision,
        ) if intent == 'revise_recommendation' else recommendation.reason
        if checked_reason is not None:
            difference = verified_recommendation_text(
                checked_reason, ordered_subjects, recommendation_index,
            )
            if difference is None or difference.operands:
                comparison_reasons.add(recommendation_index)
            checked_reason = difference.text if difference is not None else None
            if difference is not None:
                difference_operands.update(difference.operands)
        if (unsupported_user_context(recommendation.reason, user_sources)
                or checked_reason is None
                or _unsupported_text(checked_reason, [subject], constraints)):
            invalid_reasons.append(recommendation_index)
        if (preserved_reasons.get(recommendation.product_id) != recommendation.reason
                and unrequested_purpose_switch(
                    recommendation.reason, constraints.get('use_case'), user_message,
                )):
            issues.append(
                "推荐理由转向了用户未提出的其他用途，未联系当前用途"
                + str(constraints.get('use_case'))
                + "；修改预算或数量不改变用途。请按当前用途重新选品并说明依据，不用无关商品凑数。"
            )
    for claim in envelope.facts:
        try:
            result = by_id[claim.tool_call_id]
            path = claim.path.removeprefix("output.")
            value = _read(result.output, path)
            entity, relative = _fact_entity(result.output, path)
            if entity is None or entity[0] != "product_id" or UUID(str(entity[1])) not in seen:
                raise ValueError("Claim subject is not selected")
            latest = _read(allowed[str(entity[1])][0], relative)
            if type(value) is not type(claim.value) or value != claim.value:
                raise ValueError("Claim value differs from observation")
            if type(latest) is not type(value) or latest != value:
                raise ValueError("Claim is stale")
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            issues.append((f"结构化事实 {claim.tool_call_id}:{claim.path}: {exc}")[:500])
            evidence_failures.add('UNSUPPORTED_FACT')
    requested = (requested_recommendation_count(user_message, semantic_revision=semantic_revision)
                 if requested_count == "legacy" else requested_count)
    if use_default_count:
        requested = 3
    original = (revision.original_ids if revision is not None else
                tuple(r.product_id for r in previous_data.recommendations)
                if intent == "revise_recommendation" and previous_data is not None else ())
    protected = (preserved_replacement_positions(user_message, len(original))
                 if original and revision is None else ())
    protected_indices = range(len(original)) if None in protected else protected
    if any(
        index is not None and (
            index >= len(envelope.recommendations)
            or envelope.recommendations[index].product_id != original[index]
        ) for index in protected_indices
    ):
        issues.append("用户明确要求不要替换该款，应保留其原商品身份和位置。")
    replacing, index = (revision.replacement if revision is not None else replacement_reference(
        user_message, len(original), semantic_revision=semantic_revision,
    )
                        if intent == "revise_recommendation" and previous_data is not None
                        else (False, None))
    strict_replacement = revision is not None and revision.mode == 'replace_one'
    resizing = revision is None and requested is not None and (
        count_change_declared or bool(re.search(
            r"改为|改成|改到|调整为|增加到|减少到|缩减到|缩到|只留|整份|整张|总共|一共",
            user_message,
        ))
    )
    preserve_rest = revision is None and bool(re.search(
        r"(?:其余|其他|其它|前后)(?:的)?(?:[一二三四五六七八九十两0-9]*[款件个项]|位置)?"
        r"(?:全部|都)?(?:沿用|照旧|保留|保持|不变|不要改)", user_message,
    ))
    if replacing and original and (strict_replacement or not resizing or preserve_rest):
        # A replacement quantity is not permission to drop the untouched positions.
        # Count and identity validation must enforce the same resolved list scope.
        # Strict mode uses the actual source length, including a verified shortage;
        # list-describing wording cannot resize it or restore the default target.
        requested = len(original)
    shortage = False
    if requested is not None and len(envelope.recommendations) != requested:
        searches = [
            result for result in successful
            if result.tool_name in {"search_products", "search_products_filtered"}
        ]
        shortage = (
            0 < len(envelope.recommendations) == len(allowed) < requested
            and {str(identity) for identity in seen} == set(allowed)
            and bool(searches)
            and all(
                isinstance(result.output, Mapping)
                and isinstance(result.output.get("items"), (list, tuple))
                and result.output.get("has_more") is False
                for result in searches
            )
            and set(allowed).issubset(_products(searches))
        )
        if not shortage:
            issues.append(
                f'单件替换应保留原清单{len(original)}款及其他商品的位置，不能新增或删除位置。'
                if strict_replacement else
                '推荐数量未通过校验。请核对本轮明确件数并用当前原话补全requested_count；'
                '未指定时默认3件。只使用已核实的合格商品，候选不足时说明本次查询依据。'
                if use_default_count else
                "推荐数量不符合用户明确要求，不能用库存数量代替推荐数量。"
            )
    if allowed and on_evidence_failure is not None and (evidence_failures or invalid_reasons):
        # Only report facts from eligible current products. This callback carries no raw
        # text, values, identifiers, previous messages, or test expectations.
        candidates = tuple(row[0] for row in allowed.values())
        available_fields = {'price_minor', 'available'}
        for product in candidates:
            specs = product.get('specifications')
            if isinstance(specs, Mapping) and specs.get('source'):
                available_fields.update(
                    name for name in ('weight_g', 'battery_hours', 'noise_cancelling',
                                      'wearing_style') if specs.get(name) is not None
                )
        category: FailureCategory = (
            'HARD_CONSTRAINT_OR_SELECTION' if 'HARD_CONSTRAINT_OR_SELECTION' in evidence_failures
            else 'UNSUPPORTED_FACT'
        )
        on_evidence_failure(EvidenceFailure(
            category, len(candidates), tuple(sorted(available_fields)),
        ))
    if issues:
        return _unknown(issues, intent, constraints, preference_fields, draft=envelope.content)
    if invalid_reasons:
        reason_issues = ['未采用的推荐理由含无依据声明：'
                         + envelope.recommendations[index].reason[:250]
                         for index in invalid_reasons]
        if comparison_reasons.intersection(invalid_reasons):
            # A generic reason cannot repair or silently discard a claimed product difference.
            return _unknown(reason_issues, intent, constraints, preference_fields,
                            draft=envelope.content)
        purposes = ([_cited_purpose_reason(item, ordered_subjects[index], facts, constraints)
                     for index, item in enumerate(envelope.recommendations)]
                    if terminal_reason_fallback else [])
        connection = bool(purposes) and all(
            purpose is not None for purpose in purposes
        ) and all(
            unsupported_connection_use(
                envelope.recommendations[index].reason, [ordered_subjects[index]],
            ) and connection_state(ordered_subjects[index]) == 0 for index in invalid_reasons
        )
        repaired = list(envelope.recommendations)
        for index in invalid_reasons:
            item = repaired[index]
            replacement = None
            if connection:
                replacement = (purposes[index] or '') + '具体连接方式仍需核对，无法确认免线缆使用。'
            elif terminal_reason_fallback and intent == 'recommend' and revision is None:
                replacement = purposes[index] or _cited_constraint_reason(item, facts, constraints)
            if not replacement or len(replacement) > 1200:
                return _unknown(reason_issues, intent, constraints, preference_fields,
                                draft=envelope.content)
            repaired[index] = item.model_copy(update={'reason': replacement})
        candidate = envelope.model_copy(update={
            'content': '以下保留已核实的商品与顺序，逐项列出可核实的推荐依据。',
            'recommendations': tuple(repaired),
        })
        # Every ordinary check runs again, including replacement positions, facts,
        # current constraints and limits. This call cannot fall back recursively.
        text, checked = verify_shopping_answer(
            candidate.model_dump_json(), observations, intent=intent, constraints=constraints,
            preference_fields=preference_fields, user_message=user_message, previous=previous,
            run_id=run_id, answer_scope=answer_scope, requested_count=requested_count,
            count_mode=count_mode, count_change_declared=count_change_declared,
            structured_explanation_requested=structured_explanation_requested,
            selected_explanation_source=selected_explanation_source, user_history=user_history,
            semantic_revision=semantic_revision, complete_local_evidence=complete_local_evidence,
            unresolved_local_reference=unresolved_local_reference, revision=revision,
        )
        if checked.data.outcome != 'verified':
            return _unknown([*reason_issues, *checked.data.issues], intent, constraints,
                            preference_fields)
        return text, checked.model_copy(update={'data': checked.data.model_copy(update={
            'answer_origin': 'fallback',
            'issues': ('未采用缺少依据的推荐理由；已保留通过核验的选品与可核实事实。',
                       *checked.data.issues)[:20],
        })})
    if replacing:
        if index is None or index >= len(original) or index >= len(envelope.recommendations):
            return _unknown(
                ["替换目标不在上次明确推荐列表中。"], intent, constraints, preference_fields
            )
        revised = tuple(r.product_id for r in envelope.recommendations)
        if (
            ((strict_replacement or not resizing or preserve_rest)
             and len(revised) != len(original))
            or original[index] in seen
            or any(
                revised[i] != product_id
                for i, product_id in enumerate(original[:len(revised)]) if i != index
            )
        ):
            return _unknown(
                ["只替换指定款，保留其他原推荐并核对当前事实。"],
                intent,
                constraints,
                preference_fields,
            )
    # Preserve complete relevant supporting facts, including prices used in visible text.
    cited = {(f.tool_call_id, f.path) for f in facts}
    for position, field in sorted(difference_operands):
        operand_id = envelope.recommendations[position].product_id
        product, result, prefix = allowed[str(operand_id)]
        for operand_field in (field, "specifications.source"
                              if field.startswith("specifications.") else "currency"):
            path = prefix + operand_field
            if (result.tool_call_id, path) in cited:
                continue
            facts.append(decorate_fact(TaskFact(
                tool_call_id=result.tool_call_id, tool_name=result.tool_name,
                path=path, value=cast(JsonValue, _read(product, operand_field)),
                product_id=operand_id,
            ), result))
            cited.add((result.tool_call_id, path))
    for fact in observed_product_facts(successful):
        fact_result = by_id.get(fact.tool_call_id)
        if fact_result is None:
            continue
        entity, _ = _fact_entity(fact_result.output, fact.path)
        if (
            entity
            and entity[1] in {str(v) for v in seen}
            and (fact.tool_call_id, fact.path) not in cited
        ):
            facts.append(fact.model_copy(update={"product_id": UUID(str(entity[1]))}))
            cited.add((fact.tool_call_id, fact.path))
    # Keep names/currencies as typed evidence for historical explanations, too.
    for selected_id in seen:
        product, result, prefix = allowed[str(selected_id)]
        for field in ("name", "currency"):
            value = product.get(field)
            if isinstance(value, str) and (result.tool_call_id, prefix + field) not in cited:
                facts.append(
                    decorate_fact(
                        TaskFact(
                            tool_call_id=result.tool_call_id,
                            tool_name=result.tool_name,
                            path=prefix + field,
                            value=value,
                            product_id=selected_id,
                        ),
                        result,
                    )
                )
    if len(facts) > 40:
        return _unknown(
            ["推荐事实超过可完整保存的上限，请减少本次推荐数量。"],
            intent,
            constraints,
            preference_fields,
        )
    issues.extend(corrections)
    summary = envelope.content
    checked_summary = replacement_claim_text(
        summary, previous=previous_data, previous_names=previous_names,
        recommendations=envelope.recommendations, names=current_names,
        message=user_message, categories=_CATEGORIES,
        revision=revision,
    ) if intent == 'revise_recommendation' else summary
    if checked_summary is not None:
        checked_summary = constraint_claim_text(checked_summary, constraints)
    if shortage:
        target = f'默认{requested}' if use_default_count else f'要求{requested}'
        summary = (
            f"本次已核实候选只有{len(envelope.recommendations)}款，少于{target}款。"
            "以下保留符合当前条件的选择，不用无关商品凑数。"
        )
        issues.append("已按本次查询的已核实候选说明数量不足，不推断整个商品目录。")
    elif re.search(r"(?m)^[ \t]*[0-9]{1,2}[.)、．）](?![0-9])[ \t]*\S", summary):
        # Only the verified recommendation records may supply numbered rows.
        summary = f"已核对以下{len(envelope.recommendations)}款商品，逐件推荐依据如下。"
        issues.append("模型摘要重复列举商品；已保留核对通过的商品、顺序和逐件理由。")
    elif (len(summary) > 1000 or checked_summary is None
          or unsupported_user_context(summary, user_sources)
          or _unsupported_text(checked_summary, subjects, constraints)):
        summary = f"已核对以下{len(envelope.recommendations)}款商品，逐件推荐依据如下。"
        if constraints:
            summary = (
                f"已按当前条件核对以下{len(envelope.recommendations)}款商品，逐件推荐依据如下。"
            )
        issues.append("未采用模型开场中的无依据声明；已保留核对通过的商品、顺序和逐件理由。")
    lines = [summary]
    if (
        re.search(r"习惯|习性|喜好|偏好", user_message)
        and not has_user_preference_evidence(user_sources)
        and not re.search(r"不了解|尚不|还不|没有.*偏好", summary)
    ):
        lines.insert(0, "我还不了解你的具体喜好，先按当前公开商品资料给你几个选择。")
    for index, recommendation in enumerate(envelope.recommendations, 1):
        product = allowed[str(recommendation.product_id)][0]
        price = product.get("price_minor")
        money = (
            f"，{price / 100:.2f} 元"
            if type(price) is int and product.get("currency") == "CNY"
            else ""
        )
        lines.append(f"{index}. **{product.get('name', '商品')}{money}**：{recommendation.reason}")
    next_question = envelope.next_question
    if (
        next_question == "use_case"
        and not constraints.get("use_case")
        and "？" not in "".join(lines)
    ):
        lines.append("你主要希望用在哪种场景？")
    elif (
        next_question == "budget"
        and not constraints.get("max_price_minor")
        and "？" not in "".join(lines)
    ):
        lines.append("你希望预算控制在多少以内？")
    else:
        next_question = None
    text = "\n\n".join(lines)
    recommendations = tuple(
        recommendation.model_copy(
            update={
                "fact_refs": tuple(
                    ref.model_copy(update={"path": ref.path.removeprefix("output.")})
                    for ref in recommendation.fact_refs
                )
            }
        )
        for recommendation in envelope.recommendations
    )
    operation = None
    if (revision is not None and revision.mode == 'replace_one' and revision.source_valid
            and revision.target_index is not None and previous_data is not None
            and previous_data.recommendation_source_run_id is not None and run_id is not None
            and previous_data.recommendation_source_run_id != run_id
            and revision.original_ids
            == tuple(r.product_id for r in previous_data.recommendations)):
        old_choice = previous_data.recommendations[revision.target_index]
        old_facts = tuple(f for f in previous_data.facts if f.product_id == old_choice.product_id)
        removed_evidence = None
        if old_facts and _saved_subjects(previous_data, previous):
            removed_evidence = RemovedRecommendationEvidence(
                recommendation=old_choice, facts=old_facts,
            )
        operation = RecommendationOperation(
            source_run_id=previous_data.recommendation_source_run_id, result_run_id=run_id,
            target_position=revision.target_index + 1,
            before_product_ids=revision.original_ids,
            after_product_ids=tuple(item.product_id for item in recommendations),
            removed_evidence=removed_evidence,
        )
    return text, TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping",
            outcome="verified",
            intent=intent,
            constraints=dict(constraints),
            facts=tuple(facts),
            summary=summary,
            recommendations=recommendations,
            recommendation_source_run_id=run_id,
            recommendation_operation=operation,
            recommended_product_id=recommendations[0].product_id,
            recommendation_reasons=tuple(r.reason for r in recommendations[:8]),
            next_question=next_question,
            answer_origin="fallback" if issues else "grounded",
            issues=tuple(issues[:20]),
            preference_fields=("use_case",) if "use_case" in preference_fields else (),
        )
    )


def recommendation_presentation(
    original: Presentation | None,
    task: TaskOutcomeBlock,
    *,
    observations: tuple[ToolExecutionResult, ...] = (),
) -> Presentation | None:
    """Only a final choice, never the unranked retrieval pool, reaches the cards."""
    from ecommerce_agent.tools.contracts import JsonObject, to_mutable_json_object

    if task.data.intent == "explain_recommendation":
        return None
    if task.data.intent not in {"recommend", "revise_recommendation"}:
        return original
    if not task.data.recommendations:
        return None
    products: dict[UUID, ProductData] = {}
    if observations:
        # Choose raw rows before the presentation byte limit is applied. A large
        # retrieval pool can exceed it even when all final selected cards fit.
        candidates = _products([item for item in observations if isinstance(item, ToolSuccess)])
        for recommendation in task.data.recommendations:
            source = candidates.get(str(recommendation.product_id))
            if source is None:
                return None
            try:
                products[recommendation.product_id] = ProductData.model_validate(
                    to_mutable_json_object(cast(JsonObject, source[0]))
                )
            except ValidationError:
                return None
    elif original is not None:
        products = {
            item.product_id: item
            for block in original.blocks
            if isinstance(block, (ProductSearchBlock, ProductComparisonBlock))
            for item in block.data.items
        }
        products.update(
            {
                block.data.product_id: ProductData.model_validate(block.data.model_dump())
                for block in original.blocks
                if isinstance(block, ProductDetailBlock)
            }
        )
    ordered = [
        products[r.product_id] for r in task.data.recommendations if r.product_id in products
    ]
    if len(ordered) != len(task.data.recommendations):
        return None
    try:
        return Presentation(
            blocks=(
                ProductSearchBlock(
                    data=ProductSearchData(
                        items=tuple(ordered),
                        display_mode="recommendation",
                        has_more=False,
                        next_offset=None,
                    )
                ),
            )
        )
    except ValidationError:
        return None
