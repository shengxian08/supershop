# ruff: noqa: RUF001
"""Interpret explicit user changes and enforce them before business tool execution."""

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from copy import deepcopy
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from ecommerce_agent.agent.models.dialogue import (
    DialogueMetadata,
    RevisionMode,
    RevisionTarget,
    TurnIntent,
    is_policy_query,
    replacement_reference,
    requested_recommendation_count,
)
from ecommerce_agent.agent.models.interaction import UiContext
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.interaction import ordinal_index
from ecommerce_agent.commerce.shopping import ProductFilter
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolExecutionResult,
    ToolSuccess,
    to_json_object,
    to_mutable_json_object,
)

_TYPES = {
    "headphones": "耳机",
    "keyboard": "键盘",
    "speaker": "音箱",
    "lamp": "台灯",
    "charger": "充电器",
    "cup": "杯",
    "umbrella": "雨伞",
    "bag": "包",
    "vase": "花瓶",
    "diffuser": "香氛",
}
_FACETS = {
    "wearing_style",
    "excluded_wearing_styles",
    "max_weight_g",
    "min_battery_hours",
    "noise_cancelling",
    "use_case",
}
_MONEY = {"currency", "min_price_minor", "max_price_minor"}
_SEARCHES = {"search_products", "search_products_filtered"}
_CATALOG_LABELS = {
    'daily': ('daily', '日用', '日用品', '日常'),
    'digital': ('digital', '数码'), 'home': ('home', '家居'), 'other': ('other', '其他'),
}
_SEMANTIC_LISTS = {"exclude_terms", "excluded_wearing_styles", "required_features", "query_terms"}
_SEMANTIC_INTENTS = {
    "browse_catalog", "recommend", "explain_recommendation", "revise_recommendation",
    "product_detail", "compare", "quote",
}
_NUMBER = r"[0-9零〇一二三四五六七八九十百千万两]+(?:[.点][0-9零〇一二三四五六七八九]+)?"


def _explicit_catalog_category(value: object, evidence: str, message: str) -> bool:
    """Verify the declared merchandise scope, including the quote's current context."""
    # Internal contrast belongs to the quoted speaker. Remove only explicitly
    # attributed spans from this witness view; exact quotes still use the original
    # immutable user message, and occurrences after a closing quote remain eligible.
    message = re.sub(
        r'(?:(?:同事|朋友|别人|他|她)(?:说(?:过|道)?|表示(?:过)?|提到(?:过)?)|'
        r'据说|听说|转述)[，,:：\s]*'
        r'(?:“[^”]*(?:”|$)|‘[^’]*(?:’|$)|「[^」]*(?:」|$)|'
        r'"(?:\\.|[^"\\])*(?:"|$)|'
        r"'(?:\\.|[^'\\])*(?:'|$))",
        lambda match: ' ' * (match.end() - match.start()), message,
    )
    labels = _CATALOG_LABELS.get(str(value), ())
    quotes = [part.strip() for part in re.split(r'[，。；;,.!?？!\n]', evidence) if part.strip()]
    for sentence in re.split(r'[。；;.!?？!\n]', message):
        for current in re.finditer(r'[^，,]+', sentence):
            # Completed historical/reported clauses do not govern a later request.
            # An open attribution or conditional still scopes over its continuation.
            clause = current.group()
            preceding = sentence[:current.start()]
            contrast = re.match(r'\s*(?:但是|但|不过|然而|反而|而是)', clause)
            if (re.search(
                r'不要|不想|不按|不再|别|取消|撤销|排除|不是|并非|没说|不需要|无需|'
                r'不考虑|不接受|不买|不选|不挑|不看', clause,
            ) or re.search(
                r'假设|假如|如果|要是|比如|例如|举例|转述|据说|听说|'
                r'之前|上次|以前|曾经|过去|原来|'
                r'(?:同事|朋友|别人|他|她)(?:说|想|要|希望|表示|提到|的意思)', clause,
            ) or (not contrast and (
                re.search(
                    r'(?:^|[，,])\s*(?:我(?:们)?|你(?:们)?)?'
                    r'(?:假设|假如|如果|要是|比如|例如|举例)[^，,]*[，,]\s*$', preceding,
                ) or re.search(
                    r'(?:说(?:过|道)?|表示|提到(?:过)?|转述|据说|听说|'
                    r'之前|上次|以前|曾经|过去|原来)[\s:：“"「]*[，,]\s*$', preceding,
                )
            ))):
                continue
            for quote in quotes:
                if quote not in clause:
                    continue
                for label in labels:
                    token = (r'(?<![A-Za-z0-9_])' + re.escape(label) + r'(?![A-Za-z0-9_])'
                             if label.isascii() else re.escape(label))
                    # 商品/产品/用品/设备 name merchandise; 日常/日用的东西
                    # only describe a purpose and do not establish a partition.
                    merchandise = label != '日常' and (
                        (label == '日用品' and label in quote)
                        or re.search(token + r'(?:商品|产品|用品|设备|品)', quote, re.I)
                    )
                    if (merchandise
                            or re.search(token + r'(?:的)?(?:分类|类别|类目|品类|类)', quote, re.I)
                            or re.search(r'(?:分类|类别|类目|品类)[^，。；]{0,12}'
                                         + token, quote, re.I)
                            or (label != '日常' and re.search(
                                r'(?:只(?:看|选|要|推荐|考虑|从|在|挑)|'
                                r'仅(?:看|选|要|推荐|考虑|限)?|限于|限定)'
                                r'[^，。；]{0,12}' + token, quote, re.I,
                            ))):
                        return True
    return False
_NEW_CHOICE = (
    r"(?:^|[，。；])\s*(?:请|麻烦)?(?:帮我)?(?:推荐|挑选|挑|选|添)"
    r"(?!(?:选)?[第这那择]|之前|此前|原来|上次|刚才|首位|末位|中间|的?(?:理由|原因|依据))"
)
# Bare 别 is an imperative only at a boundary or after an imperative subject/modifier.
# The same boundary governs exclusion extraction and removal from positive category text.
_CATEGORY_NEGATION = (
    r"(?:不要|排除|不想要|不需要|"
    r"(?:(?<!\w)|(?<=[你您请也先再就都])|(?<=千万)|(?<=还是)|(?<=仍然))别)"
    r"(?:再)?(?:推荐|考虑|选)?\s*"
)
_POSTPOSED_EXCLUSION = re.compile(
    r"([^，。；,.!?？]{1,50}?)(?:还是|仍然|依然|也|先|就)?"
    r"(?:不要|不需要|不想要|不考虑|不接受|拒绝|排除|别推荐)(?:了|吧|的)?\s*$"
)


def _is_action_negation(fragment: str) -> bool:
    verbs = r"动|改|换|解释|说明|比较|对比|查询|搜索|取消|调整|保留|修改"
    return bool(re.match(
        rf"(?:{verbs})(?:$|一下|一遍|其他|其它|这|那|它|原来|原有|现有|剩余|另外|全部|所有|任何)|"
        rf"(?:重新|再)(?:{verbs}|选|挑|推荐)|"
        r"(?:解释|比较|对比|查询|搜索)|说明(?!书)|"
        r"(?:声称|宣称|断言|承诺|保证|说)(?:已经|已|能|会|符合|满足|通过|具备|达到|可)|"
        r"(?:按(?:照)?|根据|依据|以).{1,50}(?:推荐|介绍|说明|解释|展示|挑选|选择)",
        fragment.strip(),
    ))


def _current_ordinal_choice(message: str) -> bool:
    """A bounded contradiction witness, never an intent/identity assignment."""
    clauses = re.split(r'[，。；,;！？!?\n]', message)
    ordinal = r'第\s*([一二三四五六七八九十两0-9]+)\s*[款件个]'
    for index, clause in enumerate(clauses):
        # Earlier source/conditional clauses still govern a quoted declaration.
        # Unrecognized intervening words (past aspect, inability, read actions)
        # are deliberately outside this narrow contradiction witness.
        if re.search(r'比如|例如|譬如|假设|假如|如果|要是|举例|转述|据说|听说|说|提到|表示',
                     '，'.join(clauses[:index])):
            continue
        declaration = re.fullmatch(
            r'\s*我(?:就)?(?:选定|选用|选中|选择|选)(?:的是|了)?'
            r'(?:刚才|之前|上次|这次|原来|原先|此前|先前)?'
            r'(?:(?:推荐|展示|列出|看到)(?:的)?)?'
            r'(?:[一二三四五六七八九十两0-9]+[款件个](?:商品)?(?:中|里面|里)(?:的)?)?'
            + ordinal + r'(?:了|吧)?\s*', clause,
        )
        if declaration is None:
            continue
        # Only an unqualified declaration is a contradiction witness. Later
        # substantive clauses may cancel or change it; let the model interpret
        # them. Simple requests to inspect that choice do not cancel it.
        same_choice_read = True
        for following in clauses[index + 1:]:
            if not following.strip():
                continue
            read = re.fullmatch(
                r'\s*(?:请|麻烦|先|再|就|帮我)*(?:查看|看看|看|了解|查阅)(?:一下|下)?'
                r'(?:(?:其|它|这款|该款)(?:的)?|' + ordinal + r'(?:的)?)?'
                r'(?:详细信息|资料|详情|参数)(?:吧|一下|下)?\s*', following,
            )
            if (read is None or (read.group(1) is not None
                    and ordinal_index(read.group(1).replace('两', '二'))
                    != ordinal_index(declaration.group(1).replace('两', '二')))):
                same_choice_read = False
                break
        if same_choice_read:
            return True
    return False


def _exclusion_terms(fragment: str) -> list[str]:
    aliases = {
        "杯子": "杯", "香薰": "香氛", "这些": "", "这个": "",
        "静音": "", "降噪": "", "防水": "", "护眼": "",
    }
    terms = []
    for term in re.split(r"和|、|及|与|还有", fragment):
        term = re.sub(r"^(?:所有|全部|任何)", "", term.strip())
        term = re.sub(r"(?:继续有效|保持有效|仍然有效)$", "", term)
        term = re.sub(r"(?:类|类型)?(?:都|一律|全部)?$", "", term)
        terms.append(aliases.get(term, term))
    return [
        term for term in terms
        if term and len(term) <= 50 and not re.search(r"第|元|块|克|小时|入耳|头戴|预算|价格", term)
        and not _is_action_negation(term)
    ]


def _exclusion_release(clause: str) -> tuple[set[str], bool] | None:
    """Read explicit permission to remove named bans or clear the exclusion field."""
    clause = clause.strip()
    if re.fullmatch(
        r"(?:请)?(?:取消|撤销|解除|去掉|清空)(?:所有|全部)?(?:商品)?"
        r"(?:排除(?:词|条件|限制|项)?|禁选(?:条件|限制)?)(?:列表)?(?:了|吧)?", clause,
    ):
        return set(), True
    for pattern in (
        r"(?:请)?(?:取消|撤销|解除|去掉)(?:对)?(.{1,50}?)(?:的)?"
        r"(?:排除|禁选|禁用)(?:词|条件|限制|要求)?(?:了|吧)?",
        r"(?:不再|不用再)(?:排除|禁选|禁用)(.{1,50}?)(?:了|吧)?",
        r"(.{1,50}?)(?:也|现在|重新)?(?:可以|允许)(?:再)?"
        r"(?:考虑|推荐|选择|购买)(?:了|吧)?",
        r"(.{1,50}?)(?:不再|不用再)(?:排除|禁选|禁用)(?:了|吧)?",
    ):
        match = re.fullmatch(pattern, clause)
        if match:
            terms = set(_exclusion_terms(match.group(1)))
            if terms:
                return terms, False
    return None


def _number_value(raw: str) -> Decimal:
    digits = {char: index for index, char in enumerate("零一二三四五六七八九")}
    digits.update({"〇": 0, "两": 2})
    raw = "".join(str(digits[char]) if char in digits else char for char in raw).replace("点", ".")
    if re.fullmatch(r"\d+(?:\.\d+)?", raw):
        return Decimal(raw)
    integer, _, fraction = raw.partition(".")
    total = section = number = 0
    for char in integer:
        if char.isascii() and char.isdigit():
            number = number * 10 + int(char)
        elif char == "万":
            total += (section + number) * 10000
            section = number = 0
        elif char in "十百千":
            section += (number or 1) * {"十": 10, "百": 100, "千": 1000}[char]
            number = 0
        else:
            raise ValueError("Unsupported numeric expression")
    return Decimal(total + section + number) + (Decimal("0." + fraction) if fraction else 0)


def _numeric_unit(key: str, currency: object) -> tuple[str, int]:
    if key in {"min_price_minor", "max_price_minor"}:
        units = {
            "CNY": (r"元|块|人民币|CNY|¥|￥", 100),
            "USD": (r"美元|美金|USD|\$", 100), "EUR": (r"欧元|EUR|€", 100),
            "SGD": (r"新元|SGD", 100), "JPY": (r"日元|JPY", 1),
        }
        unit, factor = units.get(str(currency), (re.escape(str(currency)), 100))
    elif key == "max_weight_g":
        unit, factor = r"千克|公斤|kg|克|g", 1
    else:
        unit, factor = r"个小时|小时|hours?|h|天", 1
    return unit, factor


def _numeric_values(
    evidence: str, key: str, currency: object = "CNY", *, bounded: bool = False,
) -> set[Decimal]:
    unit, factor = _numeric_unit(key, currency)
    values: set[Decimal] = set()
    for match in re.finditer(
        rf"(?P<n>{_NUMBER})\s*(?P<u>{unit})(?![A-Za-z])|"
        rf"(?P<p>{unit})\s*(?P<v>{_NUMBER})", evidence, re.I,
    ):
        if bounded:
            # A number and its unit do not alone establish a requested upper/lower bound.
            # Inspect its own clause so another amount's limit cannot lend it authority.
            start = max(
                (evidence.rfind(char, 0, match.start()) for char in "，。；,!?？"), default=-1,
            )
            stops = [evidence.find(char, match.end()) for char in "，。；,!?？"]
            end = min((stop for stop in stops if stop >= 0), default=len(evidence))
            clause = evidence[start + 1:end]
            upper = bool(re.search(
                r"上限|最高|最多|至多|不超过|不高于|别超|不能超|只能花|只有|以内|以下|之下|封顶|轻于",
                clause,
            ))
            lower = bool(re.search(
                r"下限|最低|至少|起码|不低于|不少于|不能低于|撑过|超过|以上|之上", clause,
            )) and not upper
            expected = upper if key.startswith("max_") else lower
            if not expected:
                # Bare 预算300元 / 续航30小时 are conventional explicit requirements.
                conventional = (
                    key == "max_price_minor" and not lower and bool(re.search(r"预算", clause))
                ) or (
                    key == "min_battery_hours" and not upper
                    and bool(re.search(r"(?:需要|要求|要能|续航)", clause))
                )
                if not conventional:
                    continue
        raw = match.group("n") or match.group("v")
        actual_unit = (match.group("u") or match.group("p")).lower()
        scale = 1000 if actual_unit in {"千克", "公斤", "kg"} else (
            24 if actual_unit == "天" else factor
        )
        values.add(_number_value(raw) * scale)
    return values


def _semantic_numeric_values(evidence: str, key: str, currency: object) -> set[Decimal]:
    """Ground an amount and reject known opposite bounds without parsing user intent."""
    values: set[Decimal] = set()
    for clause in re.split(r"[，。；,!?？]", evidence):
        numbers = list(re.finditer(_NUMBER, clause))
        directions: dict[int, set[str]] = {}
        for bound in re.finditer(
            r"(?P<upper>上限|最高|最多|至多|不高于|封顶|轻于|"
            r"(?:不(?:得|要|能|可|许)?|别|禁止|避免)超(?:过|出)?)|"
            r"(?P<lower>下限|最低|至少|起码|不低于|不少于|重于|超过)", clause,
        ):
            target = next((number for number in numbers if number.start() >= bound.end()), None)
            previous = next((number for number in reversed(numbers)
                             if number.end() <= bound.start()), None)
            if bound.group() in {"封顶", "上限", "下限"} and previous is not None and re.fullmatch(
                r"\s*(?:元|块|人民币|美元|美金|欧元|新元|日元|CNY|USD|EUR|SGD|JPY|"
                r"千克|公斤|kg|克|g|个小时|小时|hours?|h|天)?\s*(?:为|是)?\s*",
                clause[previous.end():bound.start()], re.I,
            ):
                target = previous
            if target is None:
                target = previous
            if target is not None:
                directions.setdefault(target.start(), set()).add(
                    "upper" if bound.group("upper") else "lower"
                )
        for bound in re.finditer(r"(?P<upper>以内|以下|之下)|(?P<lower>以上|之上)", clause):
            target = next((number for number in reversed(numbers)
                           if number.end() <= bound.start()), None)
            if target is not None:
                directions.setdefault(target.start(), set()).add(
                    "upper" if bound.group("upper") else "lower"
                )
        unit, _ = _numeric_unit(key, currency)
        grounded: dict[int, set[Decimal]] = {}
        for match in re.finditer(
            rf"(?P<n>{_NUMBER})\s*(?P<u>{unit})(?![A-Za-z])|"
            rf"(?P<p>{unit})\s*(?P<v>{_NUMBER})", clause, re.I,
        ):
            position = match.start("n") if match.group("n") is not None else match.start("v")
            grounded[position] = _numeric_values(match.group(), key, currency)
        if not grounded and key in {"min_price_minor", "max_price_minor"} and re.search(
            r"价格|预算|金额|限额|单价|单件|每件|每样|每款", clause,
        ) and not re.search(
            r"克|公斤|小时|分钟|千克|元|块|美金|CNY|USD|EUR|SGD|JPY|kg|hours?|[$€¥￥]",
            clause, re.I,
        ):
            # Currency is inherited or defaults to CNY; a monetary clause may omit 元.
            factor = 1 if currency == "JPY" else 100
            if len(numbers) == 1 and re.fullmatch(
                r"\s*(?:以内|以下|以上|左右|上下)?\s*", clause[numbers[0].end():],
            ):
                grounded[numbers[0].start()] = {_number_value(numbers[0].group()) * factor}
        opposite = "lower" if key.startswith("max_") else "upper"
        for position, amounts in grounded.items():
            if opposite not in directions.get(position, set()):
                values.update(amounts)
    return values


def _semantic_count_values(evidence: str) -> set[int]:
    """Read quoted cardinal product quantities, not ordinals or counts of reasons."""
    values: set[int] = set()
    for match in re.finditer(rf"({_NUMBER})\s*(?:款|件|个|样|项|种|副)", evidence):
        if evidence[:match.start()].rstrip().endswith("第") or re.match(
            r"(?:推荐)?(?:理由|原因|解释|依据|建议|问题|条件|要求|限制|维度)",
            evidence[match.end():],
        ):
            continue
        number = _number_value(match.group(1))
        if number == number.to_integral_value():
            values.add(int(number))
    return values


class DialogueDecision:
    def __init__(
        self,
        message: str,
        mode: TaskMode | None,
        references: SessionReferences,
        *,
        ui_context: UiContext | None = None,
        allow_aftersale_preparation: bool | None = None,
        workflow_goal: str | None = None,
        shopping_v2: bool = False,
        decision_version: Literal[1, 2] = 1,
    ) -> None:
        self.shopping_v2 = shopping_v2
        self.decision_version = decision_version
        self.message, self.mode, self.references = message, mode, references
        self._evidence_message = message
        self.ui_context = ui_context
        self.allow_aftersale_preparation = allow_aftersale_preparation
        self.constraints: dict[str, object] = (
            {
                key: list(value) if isinstance(value, tuple) else value
                for key, value in (references.selected_constraints or {}).items()
            }
            if references.selected_task in {None, mode}
            else {}
        )
        self._verified_constraints = deepcopy(self.constraints)
        self._verified_preferences = set(references.preference_fields).intersection(
            self.constraints,
        )
        if workflow_goal is not None:
            self.constraints = dict(
                DialogueDecision(workflow_goal, mode, SessionReferences()).constraints
            )
        if ui_context is not None:
            filters = ui_context.filters
            ui_constraints: dict[str, object] = {}
            if filters.get("query"):
                ui_constraints["query"] = filters["query"]
            currency = filters.get("currency")
            if currency and re.fullmatch(r"[A-Z]{3}", currency):
                ui_constraints["currency"] = currency
            for key, name in (("min_price", "min_price_minor"), ("max_price", "max_price_minor")):
                value = filters.get(key)
                if value and re.fullmatch(r"\d{1,8}(?:\.\d{1,2})?", value):
                    ui_constraints[name] = int(Decimal(value) * (1 if currency == "JPY" else 100))
            self._verified_constraints.update(ui_constraints)
            if workflow_goal is None or re.search(r"当前筛选|按.*筛选|新条件", message):
                self.constraints.update(ui_constraints)
        self.preference_fields: set[str] = set(references.preference_fields)
        self.negated_use_cases: set[str] = set()
        self.removed_constraints: set[str] = set()
        if workflow_goal is not None:
            self.preference_fields.clear()
        # This snapshot precedes every language-derived mutation. Only the actual V2
        # runtime activates it; legacy callers keep their historical parser behavior.
        self.semantic_authority = False
        self.semantic_confirmed = False
        self.answer_scope: str | None = None
        self.explanation_source_run_id: UUID | None = None
        self.revision_reference: str | None = None
        self.revision_mode: RevisionMode | None = None
        self.revision_target: RevisionTarget | None = None
        self._verified_count_mode: Literal["default", "specified", "unlimited"] | None = (
            references.recommendation_count_mode
            if references.selected_task in {None, mode} else None
        )
        if (self._verified_count_mode is None
                and references.recommendation_source_run_id is None):
            self._verified_count_mode = "default"
        self._verified_requested_count = (
            references.requested_recommendation_count
            if self._verified_count_mode == "specified" else None
        )
        self.count_mode = self._verified_count_mode
        self.requested_count = self._verified_requested_count
        self.count_change_declared = False
        self._protected_hard_use_case = (
            "use_case" in self._verified_constraints
            and "use_case" not in self._verified_preferences
        )
        self.answered_question = False
        self.explicit_selection = bool(re.search(
            r"我选|选这款|选择商品|选第|选.{0,20}(?:首位|末位|中间)", message
        ))
        self.reset = bool(
            re.search(
                r"查看全部|看看全部|重新开始|重新挑|所有在售|全部在售|有哪些商品.*在售|查看在售商品",
                message,
            )
        )
        self.new_recipient = bool(
            re.search(
                r"这次.{0,8}(?:送人|送礼|送给)|给.{0,8}(?:买|挑|选).{0,5}礼物|送给(?:妈妈|爸爸|朋友|同事|家人)",
                message,
            )
        )
        if self.new_recipient:
            self.constraints.clear()
            self.preference_fields.clear()
        self.intent: TurnIntent | None = self._intent()
        if self.reset and mode == "shopping":
            self.constraints.clear()
            self.preference_fields.clear()
        before_changes = dict(self.constraints)
        self._user_changes()
        self.explicit_constraint_change = bool(
            self.removed_constraints or self.constraints != before_changes
        )

    def activate_semantic_authority(self) -> None:
        """Use verified memory and UI state until a current model decision is checked."""
        if not self.shopping_v2 or self.mode != "shopping":
            return
        if self.semantic_authority:
            return
        self.semantic_authority = True
        self.semantic_confirmed = False
        self.constraints = deepcopy(self._verified_constraints)
        self.preference_fields = set(self._verified_preferences)
        self.intent = None
        self.answer_scope = None
        self.explanation_source_run_id = None
        self.revision_reference = None
        self.revision_mode = None
        self.revision_target = None
        self.count_mode = self._verified_count_mode
        self.requested_count = self._verified_requested_count
        self.count_change_declared = False
        self._protected_hard_use_case = (
            "use_case" in self._verified_constraints
            and "use_case" not in self._verified_preferences
        )
        self.negated_use_cases.clear()
        self.removed_constraints.clear()
        self.explicit_constraint_change = False
        self.reset = self.new_recipient = self.answered_question = False
        self.explicit_selection = False

    @property
    def effective_requested_count(self) -> int | None:
        """Keep the default target separate from a user's explicit fixed count."""
        return 3 if self.count_mode == "default" else self.requested_count

    def _decision_state(self) -> tuple[
        dict[str, object], TurnIntent | None, set[str], set[str], bool, bool, str | None, bool,
        int | None, bool, Literal["default", "specified", "unlimited"] | None, bool, str | None,
        RevisionMode | None, RevisionTarget | None, UUID | None,
    ]:
        return (
            deepcopy(self.constraints), self.intent, set(self.preference_fields),
            set(self.removed_constraints), self.explicit_constraint_change,
            self.semantic_confirmed, self.answer_scope, self.explicit_selection,
            self.requested_count, self._protected_hard_use_case,
            self.count_mode, self.count_change_declared, self.revision_reference,
            self.revision_mode, self.revision_target, self.explanation_source_run_id,
        )

    def _restore_decision(self, previous: tuple[
        dict[str, object], TurnIntent | None, set[str], set[str], bool, bool, str | None, bool,
        int | None, bool, Literal["default", "specified", "unlimited"] | None, bool, str | None,
        RevisionMode | None, RevisionTarget | None, UUID | None,
    ]) -> None:
        (
            self.constraints, self.intent, self.preference_fields, self.removed_constraints,
            self.explicit_constraint_change, self.semantic_confirmed, self.answer_scope,
            self.explicit_selection,
            self.requested_count, self._protected_hard_use_case,
            self.count_mode, self.count_change_declared, self.revision_reference,
            self.revision_mode, self.revision_target, self.explanation_source_run_id,
        ) = previous

    def validate_metadata(self, value: object) -> None:
        """Validate an inner dialogue object and atomically commit its semantic delta."""
        if value is None and self.semantic_authority and self.semantic_confirmed:
            return
        previous = self._decision_state()
        try:
            if self.semantic_authority:
                self._authoritative_metadata(value)
            else:
                self._metadata(value)
        except ValueError:
            self._restore_decision(previous)
            raise

    @contextmanager
    def metadata_transaction(self) -> Iterator[None]:
        """Keep a dialogue delta atomic with validation of its current read plan."""
        previous = self._decision_state()
        try:
            yield
        except ValueError:
            self._restore_decision(previous)
            raise

    def _current_quote(self, quote: str, field: str = "evidence") -> None:
        if not quote or len(quote) > 200 or quote not in self._evidence_message:
            raise ValueError(f"{field} must quote the current user (1-200 characters)")

    def _metadata_evidence(
        self, metadata: DialogueMetadata, key: str, *, removal: bool = False,
    ) -> str:
        quotes = metadata.removal_evidence if removal else metadata.evidence
        if key in quotes:
            # Every supplied quote was validated before any semantic mutation.
            return quotes[key]
        if metadata.evidence_source == "current_user_message" and self._evidence_message.strip():
            return self._evidence_message
        field = "removal_evidence" if removal else "evidence"
        raise ValueError(
            f"{field}.{key} requires a current quote or explicit current_user_message source"
        )

    def _validate_answer_scope(self) -> None:
        if self.answer_scope == "constraints" and self.intent not in {
            "recommend", "revise_recommendation",
        }:
            raise ValueError(
                f"dialogue.answer_scope=constraints conflicts with intent={self.intent}. "
                "Keep the declared intent and use answer_scope=recommendations (or null); "
                "constraints only describes requirements for recommend/revise_recommendation."
            )

    @staticmethod
    def _require_decision_schema(metadata: dict[str, Any]) -> None:
        metadata["required"] = ["intent", "updates", "evidence"]
        intent = metadata["properties"]["intent"]
        intent.pop("default", None)
        if "anyOf" in intent:
            nonnull = next(
                option for option in intent["anyOf"] if option.get("type") != "null"
            )
            metadata["properties"]["intent"] = {
                **nonnull, **{key: value for key, value in intent.items() if key != "anyOf"},
            }

    def metadata_schema(self, *, require_decision: bool = False) -> dict[str, Any]:
        """Expose the supported semantic delta using the same domain filter types."""
        metadata = DialogueMetadata.model_json_schema()
        if self.decision_version == 1 or not self.semantic_authority:
            for field in ('decision_version', 'revision_mode', 'revision_target'):
                metadata['properties'].pop(field, None)
        else:
            metadata['properties']['decision_version'] = {
                **metadata['properties']['decision_version'], 'const': 2, 'default': 2,
            }
        if not self.semantic_authority:
            for field in (
                "remove_items", "removal_evidence", "answer_scope", "selection", "evidence_source",
                "count_mode", "revision_reference", "explanation_source_run_id",
            ):
                metadata["properties"].pop(field, None)
            if require_decision:
                self._require_decision_schema(metadata)
            return metadata
        filters = ProductFilter.model_json_schema()
        update_properties: dict[str, Any] = {}
        for field, property_ in filters["properties"].items():
            if field == "limit":
                continue
            if field == "query_terms":
                update_properties[field] = {
                    "type": "null", "description": "Only clear previously stored search terms. "
                    "Put new temporary query expansions in the tool-level query_terms array.",
                }
                continue
            if field == "use_case":
                property_["description"] = (
                    "硬用途规格：仅用户明确要求商品公开规格标注该用途时填写。"
                    "一般‘适合办公’填preferred_use_case，不因缺少用途规格就排除商品。"
                )
            elif field == "preferred_use_case":
                property_["description"] = (
                    "软用途偏好：依据商品名称、介绍和有来源用途规格排序，未知用途规格仍可候选。"
                    "一般‘适合办公’等用途需求使用此字段。"
                )
            elif field == 'category':
                property_['description'] = (
                    '硬目录分类：用户明确提出日用品/数码产品/家居用品等商品范围，'
                    '或明确选择目录分类时填写；无需“只看”或“分类”等特殊措辞。'
                    '“日常用的东西”“平时用”不是daily分类限制；普通用途填preferred_use_case，'
                    '临时发现词用工具query_terms，不要把一般用途保存成硬分类。'
                )
            elif field == "wearing_style":
                property_["description"] = (
                    "用户正向要求的佩戴方式。与excluded_wearing_styles是独立条件；"
                    "用户同时明确排斥其它方式时，即使当前正向要求已隐含排除，也必须另存排除项。"
                )
            elif field == "excluded_wearing_styles":
                property_["description"] = (
                    "用户明确拒绝的佩戴方式，独立保留。不能因为wearing_style已限定另一方式就省略；"
                    "以后取消正向佩戴要求时，这些排除项仍继续有效。"
                )
            property_.pop("default", None)
            nullable = any(item.get("type") == "null" for item in property_.get("anyOf", ()))
            update_properties[field] = property_ if nullable else {
                "anyOf": [property_, {"type": "null"}],
            }
        update_properties["required_features"] = {"anyOf": [
            {"type": "array", "maxItems": 10, "items": {
                "type": "string", "minLength": 1, "maxLength": 100,
            }}, {"type": "null"},
        ], "description": (
            "仅保存没有专用字段的具体额外硬规格，例如认证编号、接口版本或静音要求。"
            "普通用途（包括‘适合桌面办公’）只填preferred_use_case；"
            "明确要求公开用途规格时填use_case。不得把用途再复制为额外硬规格。"
            "预算、佩戴方式、重量、续航等已有专用字段也使用各自字段。"
        )}
        update_properties["requested_count"] = {
            "type": ["integer", "null"], "minimum": 1, "maximum": 20,
            "description": "Whole recommendation-list size for this turn. "
            "Not stock, reason count, or the number of local replacements. "
            "Requires a current product quantity via evidence_source or evidence.requested_count.",
        }
        update_properties['requested_count']['description'] += (
            ' For a local replacement without a whole-list resize, omit this unchanged field. '
            'Never repeat a historical count or quote an earlier user message as current evidence.'
        )
        metadata["properties"]["updates"] = {
            "type": "object", "additionalProperties": False, "maxProperties": 20,
            "properties": update_properties,
        }
        metadata.setdefault("$defs", {}).update(filters.get("$defs", {}))
        if require_decision:
            self._require_decision_schema(metadata)
            if self.decision_version == 2:
                metadata['required'].extend([
                    'decision_version', 'revision_mode', 'revision_reference', 'revision_target',
                ])
                metadata['allOf'] = [{
                    'if': {'properties': {'intent': {'const': 'revise_recommendation'}},
                           'required': ['intent']},
                    'then': {'properties': {'revision_mode': {
                        'enum': ['reselect', 'replace_one', 'replace_all'],
                    }}},
                    'else': {'properties': {field: {'type': 'null'} for field in (
                        'revision_mode', 'revision_reference', 'revision_target',
                    )}},
                }, {
                    'if': {'properties': {'revision_mode': {'const': 'replace_one'}},
                           'required': ['revision_mode']},
                    'then': {'properties': {
                        'revision_target': {'$ref': '#/$defs/RevisionTarget'},
                        'revision_reference': {'enum': ['current_display', 'saved_recommendation']},
                    }},
                    'else': {'properties': {'revision_target': {'type': 'null'}}},
                }, {
                    'if': {'properties': {'revision_mode': {'const': 'replace_all'}},
                           'required': ['revision_mode']},
                    'then': {'properties': {'revision_reference': {
                        'enum': ['current_display', 'saved_recommendation'],
                    }}},
                }]
        return metadata

    def response_schema(self, *, structured_comparison: bool = False) -> dict[str, Any]:
        """Generate the canonical V2 wire shape from the actual server envelope types."""
        from ecommerce_agent.agent.runtime.shopping_answers import ShoppingEnvelope

        if structured_comparison:
            from ecommerce_agent.agent.runtime.shopping_comparisons import (
                ShoppingComparisonEnvelope,
            )

            schema = ShoppingComparisonEnvelope.model_json_schema()
        else:
            schema = ShoppingEnvelope.model_json_schema()
        fields = {
            "outcome", "content", "facts", "recommendations", "next_question",
            "clarification_fields", "assumptions",
        }
        if structured_comparison:
            fields.add('comparison')
        schema["properties"] = {
            name: value for name, value in schema["properties"].items() if name in fields
        }
        schema["required"] = [name for name in schema.get("required", []) if name in fields]
        metadata = self.metadata_schema(require_decision=not self.semantic_confirmed)
        definitions = schema.setdefault("$defs", {})
        for name, definition in metadata.pop("$defs", {}).items():
            if name in definitions and definitions[name] != definition:
                raise ValueError(f"Conflicting response schema definition: {name}")
            definitions[name] = definition
        schema["properties"]["dialogue"] = metadata
        if self.semantic_confirmed and self.decision_version == 2:
            schema['properties']['dialogue'] = {'anyOf': [metadata, {'type': 'null'}]}
        if not self.semantic_confirmed:
            schema["required"].append("dialogue")
        schema["title"] = "ShoppingV2Response"
        schema["description"] = (
            "Canonical shopping response. "
            "Semantic intent and answer_scope belong only in dialogue. "
            "The first response requires a complete dialogue decision; "
            "after confirmation it may be omitted. "
            "Claims and product references are still verified against business observations."
        )
        return schema

    def _authoritative_metadata(self, value: object) -> None:
        metadata = DialogueMetadata.model_validate(value)
        from ecommerce_agent.agent.runtime.metadata_updates import discard_retained_updates

        metadata = discard_retained_updates(
            metadata, self.constraints, self.preference_fields, self._evidence_message,
        )
        if not self.semantic_confirmed and (
            not {"intent", "updates", "evidence"} <= metadata.model_fields_set
            or metadata.intent is None
        ):
            raise ValueError("First semantic decision requires intent, updates, and evidence")
        if ((not self.semantic_confirmed or 'decision_version' in metadata.model_fields_set)
                and metadata.decision_version != self.decision_version):
            raise ValueError(f'dialogue.decision_version must be {self.decision_version}')
        if self.decision_version == 2 and not self.semantic_confirmed and not {
            'decision_version', 'revision_mode', 'revision_reference', 'revision_target',
        } <= metadata.model_fields_set:
            raise ValueError('First protocol 2 decision requires version, revision_mode, '
                             'revision_reference and revision_target (null for other intents)')
        if self.decision_version == 1 and (
            metadata.revision_mode is not None or metadata.revision_target is not None
        ):
            raise ValueError('Revision modes require explicit protocol 2')
        # Discarded identity echoes gain no new authority. Every remaining quote,
        # including unpaired evidence/removals, must still be current; none is repaired.
        for key, quote in metadata.evidence.items():
            self._current_quote(quote, f"evidence.{key}")
        for key, quote in metadata.removal_evidence.items():
            self._current_quote(quote, f"removal_evidence.{key}")
        previous_intent = self.intent
        if metadata.intent is not None:
            if metadata.intent not in _SEMANTIC_INTENTS:
                raise ValueError("Dialogue intent outside this task")
            self.intent = metadata.intent
        if self.decision_version == 2:
            self._revision_metadata(metadata, previous_intent)
        if (self.intent == 'product_detail' and _current_ordinal_choice(self._evidence_message)
                and (metadata.selection == 'read'
                     or (metadata.selection is None and not self.explicit_selection))):
            raise ValueError(
                'dialogue.selection conflicts with the current explicit product choice. '
                'Choose selection=select with current evidence; subsequently requesting '
                'details does not cancel that choice. Preserve the intended product ID.'
            )
        if metadata.selection is not None:
            self._metadata_evidence(metadata, "selection")
            self.explicit_selection = metadata.selection == "select"
        if "answer_scope" in metadata.model_fields_set:
            self.answer_scope = metadata.answer_scope
        self._validate_answer_scope()
        if metadata.explanation_source_run_id is not None:
            if self.intent != 'explain_recommendation':
                raise ValueError('explanation_source_run_id is only valid for '
                                 'explain_recommendation')
            self.explanation_source_run_id = metadata.explanation_source_run_id
        elif self.intent != 'explain_recommendation':
            self.explanation_source_run_id = None
        if self.decision_version == 1 and "revision_reference" in metadata.model_fields_set:
            if metadata.revision_reference is not None:
                if self.intent != 'revise_recommendation':
                    raise ValueError('revision_reference is only valid for revise_recommendation')
                self._metadata_evidence(metadata, 'revision_reference')
            self.revision_reference = metadata.revision_reference
        if metadata.count_mode is not None:
            if metadata.updates.get("requested_count") is not None:
                raise ValueError("count_mode conflicts with updates.requested_count")
            self._metadata_evidence(metadata, "count_mode")
            self.count_mode = metadata.count_mode
            self.requested_count = None
            self.count_change_declared = True
        allowed = (set(ProductFilter.model_fields) - {"limit"}) | {
            "required_features", "requested_count",
        }
        if ("use_case" in metadata.updates and "preferred_use_case" in metadata.updates
                and metadata.updates["use_case"] is not None):
            raise ValueError("Specify either a hard use case or a soft preference")
        before = deepcopy(self.constraints)
        currency = metadata.updates.get("currency", self.constraints.get("currency", "CNY"))
        # Explicit removals precede additions, so changing a hard purpose to a soft
        # preference is atomic and independent of JSON property order.
        for key, value_ in sorted(metadata.updates.items(), key=lambda item: item[1] is not None):
            if key not in allowed:
                raise ValueError(f"Unsupported semantic constraint: updates.{key}")
            evidence = self._metadata_evidence(metadata, key)
            if key == "query_terms" and value_ is not None:
                raise ValueError(
                    "updates.query_terms only accepts null; use tool-level query_terms"
                )
            if key == "requested_count":
                if value_ is None:
                    self.requested_count = None
                    self.count_mode = metadata.count_mode or "default"
                    self.count_change_declared = True
                    continue
                if type(value_) is not int or not 1 <= value_ <= 20:
                    raise ValueError("updates.requested_count must be an integer from 1 to 20")
                if value_ not in _semantic_count_values(evidence):
                    raise ValueError("evidence.requested_count must quote this product quantity")
                semantic_revision = self.intent == 'revise_recommendation'
                local_replacement = (self.revision_mode == 'replace_one'
                    if self.decision_version == 2 else replacement_reference(
                        self._evidence_message, 20, semantic_revision=semantic_revision,
                    )[0])
                if local_replacement and (
                    requested_recommendation_count(
                        self._evidence_message, semantic_revision=semantic_revision,
                    ) != value_
                    and not any(
                        value_ in _semantic_count_values(clause)
                        and re.search(
                            r"整份|整张|整单|整套|整批|全部|总共|总数|一共|清单|列表", clause,
                        )
                        and not replacement_reference(
                            clause, 20, semantic_revision=semantic_revision,
                        )[0]
                        for clause in re.split(r"[，。；,.!?？]", evidence)
                    )
                ):
                    raise ValueError(
                        "requested_count is the whole-list size, not a replacement count"
                    )
                self.requested_count = value_
                self.count_mode = "specified"
                self.count_change_declared = True
                continue
            target = "use_case" if key == "preferred_use_case" else key
            hard_use_case = (
                self._protected_hard_use_case and "use_case" in self.constraints
                and "use_case" not in self.preference_fields
            )
            if key == "preferred_use_case" and value_ is None and hard_use_case:
                continue
            if value_ is None:
                if key == "use_case":
                    self._protected_hard_use_case = False
                self.constraints.pop(target, None)
                self.preference_fields.discard(target)
                self.removed_constraints.add(target)
                continue
            if target == 'category' and not _explicit_catalog_category(
                value_, evidence, self._evidence_message,
            ):
                raise ValueError(
                    'updates.category requires a current explicit merchandise scope; '
                    'general daily use is a purpose, not the daily catalog category'
                )
            if (key == "preferred_use_case" and hard_use_case
                    and self.constraints["use_case"] != value_):
                raise ValueError("A soft preference cannot replace an inherited hard use case")
            if target in {
                "min_price_minor", "max_price_minor", "max_weight_g", "min_battery_hours",
            } and (
                type(value_) is not int or Decimal(str(value_)) not in _semantic_numeric_values(
                    evidence, target, currency,
                )
            ):
                raise ValueError("Numeric constraints require the quoted amount and matching unit")
            if target == "required_features":
                self._validate_required_features(value_)
                if isinstance(value_, list) and any(
                    isinstance(feature, str) and self._purpose_only_feature(feature)
                    for feature in value_
                ):
                    raise ValueError(
                        "updates.required_features cannot duplicate an ordinary purpose; "
                        "use preferred_use_case, or use_case for a required published use case"
                    )
            else:
                typed: dict[str, object] = {target: value_}
                if target in {"min_price_minor", "max_price_minor"}:
                    typed["currency"] = currency
                ProductFilter.model_validate(typed)
            if target in _SEMANTIC_LISTS and isinstance(value_, list):
                previous_items = self.constraints.get(target, ())
                if isinstance(previous_items, (list, tuple)):
                    value_ = list(dict.fromkeys([*previous_items, *value_]))
            self.constraints[target] = value_
            self.removed_constraints.discard(target)
            if target in {"min_price_minor", "max_price_minor"}:
                self.constraints.setdefault("currency", currency)
            if target == "use_case":
                if key == "preferred_use_case":
                    # A newly described preference cannot soften an inherited hard use case.
                    if not hard_use_case:
                        self.preference_fields.add("use_case")
                else:
                    self.preference_fields.discard("use_case")
                    if value_ != self._verified_constraints.get("use_case"):
                        self._protected_hard_use_case = False
        for key, items in metadata.remove_items.items():
            if key not in _SEMANTIC_LISTS or not items or len(items) > 10 or any(
                not item or len(item) > 100 for item in items
            ):
                raise ValueError("Selective removal requires a bounded list constraint")
            self._metadata_evidence(metadata, key, removal=True)
            current = self.constraints.get(key, ())
            if not isinstance(current, (list, tuple)):
                raise ValueError("Selective removal requires a list constraint")
            self.constraints[key] = [item for item in current if item not in items]
            if not self.constraints[key]:
                self.removed_constraints.add(key)
        ProductFilter.model_validate({
            key: item for key, item in self.constraints.items() if key in ProductFilter.model_fields
        })
        if (
            self.decision_version == 2 and not self.semantic_confirmed
            and self.intent == "recommend" and self.answer_scope != "constraints"
            and self.count_mode == "default" and not self.count_change_declared
            and self.references.recommendation_source_run_id is None
        ):
            current = self._evidence_message
            count = requested_recommendation_count(current)
            # A missing delta must not silently override a single clear, current
            # cardinality. Multiple numbers or explicit resets still need a decision.
            if (
                count is not None and 1 <= count <= 20
                and _semantic_count_values(current) == {count}
                and not re.search(
                    r"不限(?:制)?(?:推荐)?数量|(?:推荐)?数量(?:不(?:限|固定)|随意)|"
                    r"不(?:再|用|要)?固定数量|不设(?:置)?(?:推荐)?数量|"
                    r"恢复默认(?:推荐)?数量|取消(?:推荐)?数量", current,
                )
            ):
                self.count_mode, self.requested_count = "specified", count
                self.count_change_declared = True
        if "required_features" in self.constraints:
            self._validate_required_features(self.constraints["required_features"])
        excluded = self.constraints.get("excluded_wearing_styles", ())
        if (
            isinstance(excluded, (list, tuple))
            and self.constraints.get("wearing_style") in excluded
        ):
            raise ValueError("A required wearing style is explicitly excluded")
        if self._excluded_discovery(self.constraints.get("product_type")):
            raise ValueError("A required product category is explicitly excluded")
        self.explicit_constraint_change |= self.constraints != before
        self.semantic_confirmed = True

    def _revision_metadata(self, metadata: DialogueMetadata, previous_intent: TurnIntent | None
                           ) -> None:
        """Require a model-declared current action; target/source binding stays server owned."""
        if self.intent != 'revise_recommendation':
            if any(value is not None for value in (
                metadata.revision_mode, metadata.revision_reference, metadata.revision_target,
            )):
                raise ValueError('Revision mode, source and target require revise_recommendation')
            self.revision_mode = self.revision_target = None
            self.revision_reference = None
            return
        changed = (previous_intent != self.intent or not self.semantic_confirmed
                   or (metadata.revision_mode is not None
                       and metadata.revision_mode != self.revision_mode))
        if changed:
            self.revision_mode = self.revision_target = None
            self.revision_reference = None
        if metadata.revision_mode is not None:
            self._metadata_evidence(metadata, 'revision_mode')
            self.revision_mode = metadata.revision_mode
        if metadata.revision_reference is not None:
            self._metadata_evidence(metadata, 'revision_reference')
            self.revision_reference = metadata.revision_reference
        if metadata.revision_target is not None:
            self._current_quote(metadata.revision_target.quote, 'revision_target.quote')
            # Position, relative position and full names all need the actual
            # verified list, not a guessed length or an ordinal inside a name.
            self.revision_target = metadata.revision_target
        if self.revision_mode is None:
            raise ValueError('revise_recommendation requires revision_mode in protocol 2')
        if self.revision_mode == 'replace_one':
            if self.revision_reference is None or self.revision_target is None:
                raise ValueError('replace_one requires an explicit source and quoted target')
        elif self.revision_target is not None:
            raise ValueError('Only replace_one may declare a revision_target')
        if self.revision_mode == 'replace_all' and self.revision_reference is None:
            raise ValueError('replace_all requires an explicit complete source list')

    @staticmethod
    def _purpose_only_feature(value: str) -> bool:
        # Field-scope validation, not an intent classifier: reject only strings
        # made entirely of a known purpose and purpose wrappers. A concrete
        # requirement such as 办公设备认证编号 must remain a hard requirement.
        text = re.sub(r"[\s，,。.!！?？:：、/]+", "", value.casefold())
        purpose = (
            r"办公|工作桌|桌面工作|电脑前|上班|通勤|运动|旅行|出差|居家|家用|游戏|"
            r"office|commute|sport|travel|home|gaming"
        )
        if not re.search(purpose, text):
            return False
        remainder = re.sub(purpose, "", text)
        return re.fullmatch(
            r"(?:适合|适用|用于|用来|使用|用途|场景|桌面|日常|主要|商品|产品|的|用|use|for)*",
            remainder,
        ) is not None

    @staticmethod
    def _validate_required_features(value: object) -> None:
        if not isinstance(value, (list, tuple)) or len(value) > 10 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 100 for item in value
        ):
            raise ValueError("Hard requirements must be at most ten nonempty short strings")

    def accept_answer_metadata(self, payload: object) -> None:
        """Apply the same contract to a final JSON response before checking its facts."""
        previous = self._decision_state()
        try:
            if not isinstance(payload, Mapping):
                raise ValueError("Semantic final answer must be a JSON object")
            final_intent = payload.get("intent")
            if "dialogue" in payload:
                if payload['dialogue'] is None and self.semantic_confirmed:
                    self._validate_answer_scope()
                    return
                metadata = DialogueMetadata.model_validate(payload["dialogue"])
                declared = metadata.intent
                if (
                    self.semantic_authority and self.semantic_confirmed
                    and declared is None and final_intent is not None
                ):
                    # A later final response may refine intent at the top level.
                    # Validate that intent together with its delta and new scope;
                    # never supply a missing mandatory first-decision intent.
                    final_intent = DialogueMetadata.model_validate({"intent": final_intent}).intent
                    metadata = metadata.model_copy(update={"intent": final_intent})
                # An explicit nested intent is the semantic authority. The redundant
                # top-level label is a compatibility projection, never a veto.
                self.validate_metadata(metadata)
            elif self.semantic_authority and not self.semantic_confirmed:
                raise ValueError("First final answer requires dialogue semantic metadata")
            else:
                if self.semantic_authority and final_intent is not None:
                    final_intent = DialogueMetadata.model_validate({"intent": final_intent}).intent
                self.accept_answer_intent(final_intent)
            if self.semantic_authority:
                self._validate_answer_scope()
        except ValueError:
            self._restore_decision(previous)
            raise

    def _intent(self) -> TurnIntent | None:
        text = self.message
        if self.mode == "shopping":
            if self.shopping_v2:
                if re.search(
                    r"(?:查看|看看|展示|展开|了解|介绍)[^，。；!?？]{0,40}(?:详情|资料|信息)", text,
                ):
                    return "product_detail"
                requested_count = requested_recommendation_count(text)
                if requested_count is not None and re.search(
                    r"改为|改成|改到|调整为|增加到|减少到|缩减到|缩到|只给|只留",
                    text,
                ):
                    return "revise_recommendation"
                if re.search(
                    r"换一批|换掉|替换|重新推荐|不合适|不需要这些|不是我要|不要.+(?:了|推荐)|调整推荐|"
                    r"换第?[一二三四五六七八九十两0-9]+[款件个项]|"
                    r"第[一二三四五六七八九十0-9]+[款件个项].*换|"
                    r"(?:中间|首|尾|最后).{0,4}(?:款|件|项).{0,4}(?:另选|重选|换)",
                    text,
                ):
                    return "revise_recommendation"
                if requested_count is not None or (
                    not self.explicit_selection and re.search(_NEW_CHOICE, text)
                ):
                    return "recommend"
                if re.search(
                    r"解释|为什么|为啥|理由|原因|依据|怎么想到|有什么用|适合我吗|哪里适合|"
                    r"有(?:何|什么|哪些).{0,6}(?:帮助|好处|作用)|能帮.{0,8}(?:什么|哪些)|"
                    r"(?:怎么|如何).{0,8}(?:对应|匹配|适合|帮助)|能.{0,5}什么.{0,3}作用",
                    text,
                ) and not re.search(
                    r"最新|现在.*(?:价格|库存)|查.*(?:价格|库存)|重新推荐|换一批", text
                ):
                    return "explain_recommendation"
            if self.reset or (
                re.search(r"(?:查看|看看|列出|浏览).*(?:商品|在售)|有哪些.*商品", text)
                and "详情" not in text
                and "比较" not in text
            ):
                return "browse_catalog"
            if re.search(r"报价|小计|总价|合计", text):
                return "quote"
            if re.search(r"比较|对比|比一下|比一比|一起比|区别|差别|哪个更|哪款更", text):
                return "compare"
            if re.search(r"详情|我选|选这款|选择商品|选第", text) or (
                self.shopping_v2
                and re.search(
                    r"(?:详细|具体)(?:介绍|信息|说明)|介绍.{0,8}第|"
                    r"(?:展示|查看|看看).{0,8}(?:资料|信息)", text,
                )
            ):
                return "product_detail"
            return "recommend"
        if self.mode == "aftersales":
            if is_policy_query(text):
                return "policy_query"
            if self.allow_aftersale_preparation is False:
                return (
                    "tracking"
                    if re.search(r"物流|快递|运单|tracking", text, re.I)
                    else "order_lookup"
                )
            negative = re.search(r"(?:不要|不想|不需要|无需|别).{0,8}(?:申请|办理|提交)", text)
            affirmative = re.search(
                r"^(?:申请|办理|提交)|(?:我想|我要|帮我|请|准备).{0,8}(?:申请|退款|退货)|"
                r"(?:准备|拟定|起草).{0,8}售后(?:提案|草稿|方案)", text
            )
            query = re.search(r"查看|查询|状态|进度|\border\b|status|lookup", text, re.I)
            tracking = re.search(r"物流|快递|运单|发货|tracking", text, re.I)
            if negative or (query and not affirmative):
                return "tracking" if tracking else "order_lookup"
            if affirmative:
                return "aftersale_request"
            if tracking:
                return "tracking"
            if "订单" in text:
                return "order_lookup"
            previous = references_intent(self.references)
            return previous if previous and previous != "policy_query" else "aftersale_request"
        return None

    def _user_changes(self) -> None:
        if self.mode != "shopping":
            return
        text = self.message
        category_text = text
        if self.shopping_v2:
            # Double negation is not an explicit category ban or selection.
            category_clauses = [
                clause for clause in re.split(r"[，。；,.!?？]", text)
                if not re.search(
                    r"(?:不是|并非|没说|没有说)\s*(?:不要|不需要|不想要|不考虑|排除)", clause
                )
            ]
            category_text = "，".join(category_clauses)
            prior_required = self.constraints.get("required_features", ())
            required = (
                [str(v) for v in prior_required]
                if isinstance(prior_required, (list, tuple))
                else []
            )
            for requirement_match in re.finditer(
                r"(?<!不)(?:必须|一定要|只要|需要|要求)[^，。；]{0,8}?"
                r"(静音|防水|护眼|兼容[^，。；？]{1,25})",
                text,
            ):
                required.append(requirement_match.group(1))
            if required:
                self.constraints["required_features"] = list(dict.fromkeys(required))[:10]
            if re.search(r"不要求静音|不用静音|取消静音|不需要静音", text):
                self.constraints["required_features"] = [v for v in required if v != "静音"]
            prior_excluded = self.constraints.get("exclude_terms", ())
            excluded = (
                [str(v) for v in prior_excluded]
                if isinstance(prior_excluded, (list, tuple))
                else []
            )
            active_clauses = []
            released = False
            for clause in category_clauses:
                release = _exclusion_release(clause)
                if release is not None:
                    terms, clear_all = release
                    excluded = [] if clear_all else [term for term in excluded if term not in terms]
                    released = True
                    continue
                active_clauses.append(clause)
                for exclusion_match in re.finditer(
                    _CATEGORY_NEGATION + r"([^，。；,.!?？]{1,60})", clause,
                ):
                    # Inspect the whole action before stripping follow-up instructions.
                    if _is_action_negation(exclusion_match.group(1)):
                        continue
                    fragment = re.split(
                        r"了|换|推荐|预算|其他|其它|但|只要", exclusion_match.group(1),
                    )[0]
                    excluded.extend(_exclusion_terms(fragment))
                postposed = _POSTPOSED_EXCLUSION.fullmatch(clause.strip())
                if postposed:
                    excluded.extend(_exclusion_terms(postposed.group(1)))
            category_clauses = active_clauses
            if excluded or released:
                self.constraints["exclude_terms"] = list(dict.fromkeys(excluded))[:10]
            category_text = "，".join(
                clause for clause in category_clauses
                if _POSTPOSED_EXCLUSION.fullmatch(clause.strip()) is None
            )
        replacement = re.search(r"(?:换成|改选|改买|改为|改成)\s*([^，。,.\s]+)", category_text)
        category_text = replacement.group(1) if replacement else category_text
        if self.shopping_v2:
            # Negation scopes over the entire coordinated category phrase.
            category_text = re.sub(
                _CATEGORY_NEGATION + r"[^，。；,.!?？]*(?=[，。；,.!?？]|$)",
                "",
                category_text,
            )
            excluded_terms = self.constraints.get("exclude_terms", ())
            current_kind = self.constraints.get("product_type")
            if (
                isinstance(current_kind, str)
                and isinstance(excluded_terms, (list, tuple))
                and any(term in {_TYPES.get(current_kind), current_kind} for term in excluded_terms)
            ):
                for key in {"product_type", *_FACETS - {"use_case"}}:
                    self.constraints.pop(key, None)
            if self._excluded_discovery(self.constraints.get("query")):
                self.constraints.pop("query", None)
        for kind, word in _TYPES.items():
            if self._excluded_discovery(kind):
                continue
            mentioned = word in category_text or kind in category_text.lower()
            if kind == "bag":
                mentioned = bool(re.search(r"包(?!住|含|括|耳|覆|裹)|\bbag\b", category_text, re.I))
            if mentioned and not re.search(
                r"(?:不要|不想要|不需要|排除)\s*" + word, category_text
            ):
                if self.constraints.get("product_type") not in {None, kind}:
                    retained = _MONEY | (
                        {"use_case", "exclude_terms"} if self.shopping_v2 else set()
                    )
                    self.constraints = {k: v for k, v in self.constraints.items() if k in retained}
                    if not self.shopping_v2:
                        self.preference_fields.clear()
                self.constraints["product_type"] = kind
                break
        styles = {
            "入耳": "in_ear", "头戴": "over_ear", "罩耳": "over_ear",
            "包耳": "over_ear", "贴耳": "on_ear",
        }
        for clause in re.split(r"[，。；,.!?？]|但是|不过|但", text):
            if self.shopping_v2 and re.search(
                r"(?:不是|并非|没说|没有说)\s*(?:不要|不需要|不想要|不考虑|不接受|拒绝|排除)",
                clause,
            ):
                continue
            for mention in re.finditer("|".join(styles), clause):
                if self._excluded_discovery("headphones"):
                    continue
                style = styles[mention.group()]
                self.constraints["product_type"] = "headphones"
                negated = re.search(
                    r"(?:不要|排除|不想要|不需要|不考虑|不接受|拒绝|不能|不用|别)(?:用|选|推荐)?",
                    clause[:mention.start()],
                ) or _POSTPOSED_EXCLUSION.fullmatch(clause.strip())
                if negated:
                    old = self.constraints.get("excluded_wearing_styles", ())
                    self.constraints["excluded_wearing_styles"] = list(
                        dict.fromkeys([*(old if isinstance(old, (list, tuple)) else ()), style])
                    )
                    if self.constraints.get("wearing_style") == style:
                        self.constraints.pop("wearing_style", None)
                else:
                    self.constraints["wearing_style"] = style
        for key, pattern in (
            ("max_weight_g", r"(?:不超过|最多|重量(?:上限)?(?:为|是)?|轻于)\s*(\d+)\s*(?:克|g\b)"),
            ("min_battery_hours", r"续航(?:至少|不低于|大于等于|要求)?\s*(\d+)\s*(?:小时|h\b)"),
        ):
            match = re.search(pattern, text, re.I)
            if match:
                self.constraints[key] = int(match.group(1))
        if re.search(r"(?:不要|不需要|不用)(?:主动)?降噪", text):
            self.constraints["noise_cancelling"] = False
        elif re.search(r"需要降噪|要降噪|支持降噪|有降噪", text):
            self.constraints["noise_cancelling"] = True
        number = _NUMBER if self.shopping_v2 else r"\d+(?:\.\d{1,2})?"
        budget = re.search(
            rf"预算(?:上限)?(?:改成|改为|调整到|提高到|降到|为|是|到)?\s*({number})",
            text,
        )
        if self.references.pending_question == "budget":
            bare = re.fullmatch(rf"\s*({number})\s*(?:元|块|人民币)?[。.!]?", text)
            if bare:
                budget = bare
                self.answered_question = True
        for case, pattern in (
            (
                "office",
                r"办公|office|工作桌|桌面工作|电脑前|工作效率|上班用"
                if self.shopping_v2
                else r"办公|office",
            ),
            ("gaming", r"游戏|gaming"),
            ("commute", r"通勤|commut"),
            ("sport", r"运动|sport"),
            ("travel", r"旅行|出差|travel"),
            ("home", r"居家|家用|home"),
        ):
            if re.search(pattern, text, re.I):
                if self.shopping_v2 and re.search(
                    r"(?:不是|并非|不需要|不要|不用|不再|不)(?:用于|用来|适合)?\s*(?:"
                    + pattern + ")",
                    text,
                    re.I,
                ):
                    self.negated_use_cases.add(case)
                    if self.constraints.get("use_case") == case:
                        self.constraints.pop("use_case", None)
                        self.preference_fields.discard("use_case")
                    continue
                self.constraints["use_case"] = case
                if (
                    self.shopping_v2
                    or self.references.pending_question == "use_case"
                    or re.search(r"先按|暂按|初步|偏好|主要", text)
                ):
                    self.preference_fields.add("use_case")
                    self.answered_question = True
                hard_purpose = (
                    re.search(
                        r"(?:必须|只要|仅限|一定)(?:用于|用来|是|要|适合|支持|为)?(?:"
                        + pattern
                        + ")",
                        text,
                        re.I,
                    )
                    if self.shopping_v2
                    else re.search(r"必须|只要|仅限|一定", text)
                )
                if hard_purpose:
                    self.preference_fields.discard("use_case")
                break
        if budget is None and self.shopping_v2:
            budget = re.search(
                r"(?:价格|单价|每件价格|金额)(?:上限|最高)(?:为|是)?\s*"
                r"(\d+(?:\.\d{1,2})?)\s*(?:元|块|人民币)",
                text,
            )
        if budget is None:
            budget = re.search(r"(?:不超过|最多)\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块|人民币)", text)
        if budget is None:
            budget = re.search(r"(\d+(?:\.\d{1,2})?)\s*(?:元|块)?(?:以内|以下|之内|封顶)", text)
        if budget:
            self.constraints["max_price_minor"] = int(_number_value(budget.group(1)) * 100)
            self.constraints["currency"] = "CNY"
        elif self.shopping_v2:
            for clause in re.split(r"[，。；,.!?？]", text):
                if re.search(
                    r"预算|上限|封顶|不高于|不超过|别超|最多|至多|只能花|以内|以下|之下", clause
                ):
                    amounts = _numeric_values(clause, "max_price_minor", "CNY")
                    if len(amounts) == 1:
                        self.constraints["max_price_minor"] = int(next(iter(amounts)))
                        self.constraints["currency"] = "CNY"
        foreign = re.search(r"预算\s*(USD|EUR|SGD|JPY)\s*(\d+(?:\.\d{1,2})?)", text, re.I)
        if foreign:
            currency = foreign.group(1).upper()
            self.constraints["currency"] = currency
            self.constraints["max_price_minor"] = int(
                Decimal(foreign.group(2)) * (1 if currency == "JPY" else 100)
            )
        budget_text = text
        if self.shopping_v2:
            budget_text = "，".join(
                clause for clause in re.split(r"[，。；,.!?？]", text)
                if not re.search(r"(?:不要|别|不必|无需|不)(?:再)?(?:取消|去掉|移除)", clause)
            )
        cancel_budget = re.search(r"预算不限|不限预算|取消预算|去掉预算", budget_text)
        if self.shopping_v2:
            cancel_budget = cancel_budget or re.search(
                r"(?:预算|价格)(?:限制|上限)?(?:取消|去掉|移除|不限|不设限|无限制)|"
                r"(?:不限制|不限|不设)(?:预算|价格)(?:上限)?|"
                r"(?:预算|价格|钱|金额)(?:的)?(?:限制|上限)?(?:撤销|取消)|"
                r"(?:不用管|不必管|撤销)(?:预算|价格|钱|金额)(?:的)?(?:限制|上限)?", budget_text,
            )
        if cancel_budget:
            self.constraints.pop("max_price_minor", None)
            self.constraints.pop("min_price_minor", None)
            if self.shopping_v2:
                self.removed_constraints.update({"max_price_minor", "min_price_minor"})

    def _excluded_discovery(self, value: object) -> bool:
        if not self.shopping_v2 or not isinstance(value, str):
            return False
        excluded = self.constraints.get("exclude_terms", ())
        return isinstance(excluded, (list, tuple)) and any(
            isinstance(term, str) and term and term in _TYPES.get(value, value)
            for term in excluded
        )

    def _metadata(self, value: object) -> None:
        metadata = DialogueMetadata.model_validate(value)
        allowed = set(ProductFilter.model_fields) - {"limit", "query"}
        if metadata.intent is not None:
            valid = (
                {"browse_catalog", "recommend", "product_detail", "compare", "quote"}
                | (
                    {"explain_recommendation", "revise_recommendation"}
                    if self.shopping_v2
                    else set()
                )
                if self.mode == "shopping"
                else {"order_lookup", "tracking", "policy_query", "aftersale_request"}
            )
            if metadata.intent not in valid:
                raise ValueError("Dialogue intent outside this task")
            explicit = re.search(
                r"在售|全部|重新开始|推荐|详情|比较|对比|报价|申请|办理|查看|查询|物流|快递|运单|我选|选这款",
                self.message,
            )
            explicit_recommendation = (
                self.shopping_v2
                and self.intent in {"recommend", "revise_recommendation"}
                and (
                    self.explicit_constraint_change
                    or requested_recommendation_count(self.message) is not None
                    or bool(re.search(_NEW_CHOICE, self.message))
                )
            )
            if explicit_recommendation and metadata.intent not in {
                "recommend",
                "revise_recommendation",
            }:
                metadata = metadata.model_copy(update={"intent": self.intent})
            protected_target = self.explicit_selection and self.intent == "product_detail"
            protected_revision = self.intent == "revise_recommendation" and bool(re.search(
                r"换掉|替换|只换|另选|重选|缩到|缩减到|改为|改成|只留", self.message
            ))
            intent_evidence = metadata.evidence.get("intent")
            if intent_evidence is not None and (
                not intent_evidence or len(intent_evidence) > 200
                or intent_evidence not in self.message
            ):
                raise ValueError("Intent evidence must quote the current user")
            if (self.mode == "aftersales"
                    and metadata.intent in {"order_lookup", "tracking", "policy_query"}
                    and (intent_evidence is not None
                         or metadata.evidence_source == "current_user_message")) or (
                not self.shopping_v2 and explicit is None
            ) or (
                self.shopping_v2 and not protected_target and not protected_revision
            ):
                self.intent = metadata.intent
        current_decision = (
            DialogueDecision(
                self.message, self.mode,
                SessionReferences(pending_question=self.references.pending_question),
                shopping_v2=True,
            )
            if self.shopping_v2 and metadata.updates else None
        )
        current = dict(current_decision.constraints) if current_decision is not None else {}
        if current_decision is not None:
            # Ordinary category mentions and soft purpose guesses are hints. Only an
            # affirmative selection or a hard requirement can veto semantic refinement.
            kind = current.get("product_type")
            word = _TYPES.get(str(kind), "")
            if word and not re.search(
                r"(?:推荐|选择?|买|要|找|换成|改成|改为|改买|改选)\s*"
                r"(?:一[款件个副]|[这那]款)?[^，。；]{0,4}" + re.escape(word), self.message,
            ) and not re.fullmatch(r"\s*" + re.escape(word) + r"[。.!！]?\s*", self.message):
                current.pop("product_type", None)
            if "use_case" in current_decision.preference_fields:
                current.pop("use_case", None)
        before_updates = dict(self.constraints)
        for key, value_ in metadata.updates.items():
            evidence = metadata.evidence.get(key, "")
            if (
                key not in allowed
                or not evidence
                or len(evidence) > 200
                or evidence not in self.message
            ):
                raise ValueError("Constraint update lacks current user evidence")
            if value_ is not None and (
                key in self.removed_constraints
                or (key == "product_type" and self._excluded_discovery(value_))
            ):
                raise ValueError("Constraint update contradicts explicit constraint removal")
            if self.shopping_v2:
                self._semantic_update(
                    key, value_, evidence, current,
                    metadata.updates.get("currency", self.constraints.get("currency", "CNY")),
                )
                continue
            if (
                self.shopping_v2
                and key in {"use_case", "preferred_use_case"}
                and value_ is not None
            ):
                if isinstance(value_, str) and value_ in self.negated_use_cases:
                    raise ValueError("Constraint update contradicts explicit purpose negation")
                current = self.constraints.get("use_case")
                if current is not None and current != value_:
                    raise ValueError("Constraint update contradicts explicit user interpretation")
                if current is None:
                    if re.search(r"(?:不要|不想|不用|不需要|并非|不是|别)", evidence):
                        raise ValueError("Negative purpose evidence cannot establish a preference")
                    preferred = ProductFilter.model_validate({"preferred_use_case": value_})
                    self.constraints["use_case"] = preferred.preferred_use_case
                    self.preference_fields.add("use_case")
                # A preference alias never softens an existing hard requirement.
                continue
            if value_ is None:
                if key not in removal_targets(evidence):
                    raise ValueError("Constraint removal lacks user instruction")
                self.constraints.pop(key, None)
                self.preference_fields.discard(key)
            elif key in _FACETS | _MONEY | {"product_type"} and key not in self.constraints:
                evidence_decision = DialogueDecision(
                    self.message if self.shopping_v2 else evidence,
                    self.mode,
                    SessionReferences(),
                    shopping_v2=self.shopping_v2,
                )
                if evidence_decision.constraints.get(key) != value_:
                    raise ValueError("Constraint evidence does not support this value")
                self.constraints[key] = value_

            elif key in self.constraints and to_json_object({key: self.constraints[key]}) != (
                to_json_object({key: value_})
            ):
                raise ValueError("Constraint update contradicts explicit user interpretation")
            else:
                self.constraints[key] = value_
        if self.shopping_v2 and metadata.updates:
            ProductFilter.model_validate({
                key: value for key, value in self.constraints.items()
                if key in ProductFilter.model_fields
            })
            excluded_styles = self.constraints.get("excluded_wearing_styles", ())
            if isinstance(excluded_styles, (list, tuple)) and (
                self.constraints.get("wearing_style") in excluded_styles
            ):
                raise ValueError("A required wearing style is explicitly excluded")
            if self._excluded_discovery(self.constraints.get("product_type")):
                raise ValueError("A required product category is explicitly excluded")
            self.explicit_constraint_change |= self.constraints != before_updates

    def _semantic_update(
        self, key: str, value: object, evidence: str,
        current: dict[str, object], currency: object,
    ) -> None:
        target = "use_case" if key == "preferred_use_case" else key
        if value is None:
            if target not in removal_targets(evidence):
                raise ValueError("Constraint removal lacks user instruction")
            if target in current and current[target] not in ([], ()):
                raise ValueError("Removal contradicts this turn's explicit requirement")
            self.constraints.pop(target, None)
            self.preference_fields.discard(target)
            self.removed_constraints.add(target)
            return
        typed = {target: value}
        if target in {"min_price_minor", "max_price_minor"}:
            typed["currency"] = currency
        ProductFilter.model_validate(typed)
        exclusions = {"exclude_terms", "excluded_wearing_styles"}
        contradiction = target in current and to_json_object({target: current[target]}) != (
            to_json_object({target: value})
        )
        if target in exclusions and isinstance(value, (list, tuple)):
            required = current.get(target, ())
            contradiction = isinstance(required, (list, tuple)) and not set(required) <= set(value)
        if contradiction:
            raise ValueError("Constraint update contradicts this turn's explicit requirement")
        numeric_fields = {"min_price_minor", "max_price_minor", "max_weight_g", "min_battery_hours"}
        if target in numeric_fields and (
            type(value) is not int or Decimal(str(value)) not in _numeric_values(
                evidence, target, currency, bounded=target not in current,
            )
        ):
            raise ValueError("Numeric constraints require the quoted amount and matching unit")
        if target == "use_case":
            if isinstance(value, str) and value in self.negated_use_cases:
                raise ValueError("Constraint update contradicts explicit purpose negation")
            clauses = re.split(r"[，。；,.!?？]|但是|不过|但", evidence)
            if not any(
                clause.strip() and not re.match(
                    r"(?:我)?(?:不要|不想|不用|不需要|并非|不是|别)", clause.strip()
                ) for clause in clauses
            ):
                raise ValueError("Negative purpose evidence cannot establish a preference")
            if self.constraints.get(target) != value:
                self.preference_fields.add(target)
        if target == "product_type" and self.constraints.get(target) is not None and (
            self.constraints[target] != value
        ):
            for facet in _FACETS - {"use_case"}:
                if facet not in current:
                    self.constraints.pop(facet, None)
        if target in exclusions and isinstance(value, list):
            previous = self.constraints.get(target, ())
            if isinstance(previous, (list, tuple)):
                supported = current.get(target, ())
                explicit_addition = (
                    bool(value) and isinstance(supported, (list, tuple))
                    and set(value) <= set(supported)
                )
                if (
                    target == "exclude_terms" and set(value) < set(previous)
                    and not explicit_addition
                ):
                    # Additions are a delta; a strict subset is an attempted deletion.
                    # Explicitly released terms were already removed from current state.
                    raise ValueError("Removing exclusions requires explicit current permission")
                value = list(dict.fromkeys([*previous, *value]))
        self.constraints[target] = value

    def accept_answer_intent(self, value: object) -> None:
        """Let a final semantic answer refine an implicit read goal, never explicit limits."""
        if (self.mode == "aftersales" and isinstance(value, str)
                and value in {"order_lookup", "tracking", "policy_query"}):
            self.validate_metadata({"intent": value, "evidence_source": "current_user_message"})
            return
        if not self.shopping_v2 or not isinstance(value, str):
            return
        if self.semantic_authority:
            if not self.semantic_confirmed:
                return
            self.validate_metadata({"intent": value})
            return
        try:
            self._metadata({"intent": value})
        except ValueError:
            return

    def needs_order_selection(
        self, request: ToolCallRequest, observations: tuple[ToolExecutionResult, ...]
    ) -> bool:
        if self.mode != "aftersales" or request.name not in {
            "get_order",
            "get_order_status",
            "get_aftersales_context",
        }:
            return False
        target = request.arguments.get("order_no", request.arguments.get("order_id"))
        if not isinstance(target, str):
            return False
        if re.search(
            r"(?<![A-Za-z0-9_-])" + re.escape(target) + r"(?![A-Za-z0-9_-])", self.message
        ):
            return False
        if self.ui_context is not None and any(
            entity.kind == "order" and str(entity.id) == target
            for entity in self.ui_context.selection
        ):
            return False
        if target == self.references.selected_order_no and (
            self.references.pending_question == "reason"
            or re.search(r"这笔|这单|这个订单", self.message)
        ):
            return False
        if self.intent in {"order_lookup", "tracking"}:
            # A current owned read can establish several query candidates across
            # pages. This does not select a mutation or aftersale target.
            for observed in observations:
                if (
                    not isinstance(observed, ToolSuccess)
                    or observed.tool_name not in {
                        "list_customer_orders", "get_order", "get_order_status",
                        "get_aftersales_context",
                    }
                    or not isinstance(observed.output, Mapping)
                ):
                    continue
                items = observed.output.get("items")
                candidates = (
                    items if observed.tool_name == "list_customer_orders"
                    and isinstance(items, (list, tuple)) else (observed.output,)
                )
                if any(
                    isinstance(item, Mapping)
                    and target in {item.get("order_no"), item.get("order_id")}
                    for item in candidates
                ):
                    return False
            return True
        latest = next(
            (
                r
                for r in reversed(observations)
                if isinstance(r, ToolSuccess) and r.tool_name == "list_customer_orders"
            ),
            None,
        )
        if latest is not None and isinstance(latest.output, Mapping):
            items = latest.output.get("items")
            if (
                isinstance(items, (list, tuple))
                and len(items) == 1
                and latest.output.get("has_more") is False
                and isinstance(items[0], Mapping)
            ):
                return target not in {items[0].get("order_no"), items[0].get("order_id")}
        return True

    def prepare(
        self, request: ToolCallRequest, *, local_replacement_count: int | None = None,
    ) -> ToolCallRequest:
        previous = self._decision_state()
        try:
            return self._prepare(request, local_replacement_count=local_replacement_count)
        except ValueError:
            self._restore_decision(previous)
            raise

    def _prepare(
        self, request: ToolCallRequest, *, local_replacement_count: int | None = None,
    ) -> ToolCallRequest:
        arguments = to_mutable_json_object(request.arguments)
        metadata = arguments.pop("dialogue", None)
        if metadata is not None:
            self.validate_metadata(metadata)
        elif self.semantic_authority and not self.semantic_confirmed:
            raise ValueError("First tool call requires dialogue semantic metadata")
        if (
            request.name in {"get_order", "get_order_status", "get_aftersales_context"}
            and self.intent == "aftersale_request"
            and self.references.selected_order_no
            and self.references.pending_question == "reason"
            and not (
                self.ui_context is not None
                and any(e.kind == "order" for e in self.ui_context.selection)
            )
            and not re.search(r"订单\s*[A-Za-z0-9]|\border\s+[A-Za-z0-9]", self.message, re.I)
        ):
            arguments.pop("order_id", None)
            arguments["order_no"] = self.references.selected_order_no
        if request.name in _SEARCHES and self.mode == "shopping":
            if self.intent == "browse_catalog" and self.reset:
                arguments = {k: v for k, v in arguments.items() if k in {"limit", "offset"}}
                arguments.update(query="", available_only=False)
            else:
                for key in self.removed_constraints:
                    arguments.pop(key, None)
                if self.shopping_v2:
                    hard_fields = _FACETS | {
                        "min_price_minor", "max_price_minor", "exclude_terms",
                    }
                    for key in hard_fields:
                        if key not in self.constraints and arguments.get(key) not in (None, (), []):
                            raise ValueError("New hard filters require quoted dialogue evidence")
                transient_terms = arguments.get('query_terms', ())
                if (self.shopping_v2 and self.semantic_authority and self.semantic_confirmed
                        and self.intent == 'revise_recommendation'
                        and request.name == 'search_products_filtered'
                        and type(local_replacement_count) is int
                        and 1 <= local_replacement_count <= 20
                        and self.requested_count in (None, local_replacement_count)
                        and isinstance(transient_terms, (tuple, list))
                        and 4 < len(transient_terms) <= 20):
                    # A complete local scope needs retained items and alternatives.
                    # Validate optional discovery, then prepare the same verified
                    # constraints below, without transient narrowing. The business
                    # contract still accepts at most four actual query terms.
                    for term in transient_terms:
                        ProductFilter.model_validate({'query_terms': [term]})
                    ProductFilter.model_validate({**arguments, 'query_terms': ()})
                    arguments = {'query': ''}
                if (self.shopping_v2 and 'category' not in self.constraints
                        and arguments.get('category') is not None):
                    raise ValueError('New category hard filters require quoted dialogue evidence')
                arguments.update(to_mutable_json_object(to_json_object(self.constraints)))
                if self._excluded_discovery(arguments.get("product_type")):
                    arguments.pop("product_type", None)
                if self._excluded_discovery(arguments.get("query")):
                    arguments["query"] = ""
                arguments.pop("required_features", None)
                if "use_case" in self.preference_fields:
                    arguments.pop("use_case", None)
                kind = self.constraints.get("product_type")
                if isinstance(kind, str) and kind in _TYPES:
                    if arguments.get("query", "") in {
                        "",
                        kind,
                        _TYPES[kind],
                        "headphone",
                        "earbuds",
                        "入耳式耳机",
                        "头戴式耳机",
                        "贴耳式耳机",
                    }:
                        arguments["query"] = _TYPES[kind]
                    # Product names are discovery evidence; unknown specifications
                    # still cannot satisfy a wearing/weight/battery hard condition.
                    if not any(k in arguments and arguments[k] is not None for k in _FACETS):
                        arguments.pop("product_type", None)
                arguments.setdefault("available_only", True)
            if "use_case" in self.preference_fields:
                arguments.pop("use_case", None)
                if self.shopping_v2 and request.name == "search_products_filtered":
                    preferred = self.constraints.get("use_case")
                    if isinstance(preferred, str):
                        arguments["preferred_use_case"] = preferred
            if (
                self.shopping_v2
                and request.name == "search_products_filtered"
                and self.intent in {"recommend", "revise_recommendation"}
            ):
                arguments["limit"] = 20
            if request.name == "search_products_filtered":
                arguments.pop("offset", None)
                ProductFilter.model_validate(arguments)
        if (request.name == "get_product_detail" and self.explicit_selection
                and not self.semantic_authority):
            ordinal = re.search(r"第\s*([一二三四五六七八九十百零0-9]+)", self.message)
            if ordinal:
                raw = ordinal.group(1)
                index = ordinal_index(raw)
                ids = self.references.candidate_product_ids
                truncated = self.references.candidates_truncated
                if self.ui_context is not None and any(
                    e.kind == "product" for e in self.ui_context.candidates
                ):
                    ids = tuple(e.id for e in self.ui_context.candidates if e.kind == "product")
                    truncated = self.ui_context.truncated and not self.ui_context.candidates_prefix
                if truncated or index is None or index >= len(ids):
                    raise ValueError("Selection requires complete displayed candidate identities")
                arguments["product_id"] = str(ids[index])
        return request.model_copy(update={"arguments": to_json_object(arguments)})


def references_intent(references: SessionReferences) -> TurnIntent | None:
    return references.last_turn_intent


def removal_targets(evidence: str) -> set[str]:
    clear_exclusions = any(
        release is not None and release[1]
        for clause in re.split(r"[，。；,.!?？]", evidence)
        for release in [_exclusion_release(clause)]
    )
    if not re.search(r"不限|取消|去掉|不要求|重新|撤销|不用管|不必管", evidence):
        return {"exclude_terms"} if clear_exclusions else set()
    if re.search(r"重新开始|重新挑|所有条件不限|取消全部条件", evidence):
        return set(ProductFilter.model_fields) - {"limit", "query"}
    targets: set[str] = {"exclude_terms"} if clear_exclusions else set()
    for keys, pattern in (
        ({"max_price_minor", "min_price_minor"}, "预算|价格|金额|钱"),
        ({"wearing_style", "excluded_wearing_styles"}, "佩戴|入耳|头戴|贴耳"),
        ({"max_weight_g"}, "重量"),
        ({"min_battery_hours"}, "续航"),
        ({"noise_cancelling"}, "降噪"),
        ({"use_case"}, "用途|场景"),
        ({"currency"}, "币种"),
        ({"product_type"}, "品类|商品类型"),
        ({"available_only"}, "现货|库存"),
    ):
        if re.search(pattern, evidence):
            targets.update(keys)
    return targets
