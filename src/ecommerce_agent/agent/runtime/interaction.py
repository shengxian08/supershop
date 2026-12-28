"""Turn intent, bounded entity resolution and business-evidence task progress.

UI labels and model plans are hints. Only current tool observations can complete a
step, and only current user language can make a mutating tool available.
"""

# ruff: noqa: RUF001
import json
import re
from collections.abc import Mapping
from contextlib import suppress
from typing import Literal, cast
from uuid import UUID

from ecommerce_agent.agent.models.dialogue import (
    _PRODUCT_ORDINAL,
    _RELATIVE_PRODUCT_ORDINAL,
    bounded_product_position,
    is_policy_query,
)
from ecommerce_agent.agent.models.interaction import (
    EntityKind,
    UiContext,
    UiEntity,
    WorkflowAction,
    WorkflowKind,
    WorkflowPlan,
    WorkflowProposal,
    WorkflowStatus,
    WorkflowStep,
)
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.dispatch import BATCH_TOOL, DispatchDecision, resume_supplement
from ecommerce_agent.portfolio.purchase_intent import parse_purchase_intent
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolExecutionResult,
    ToolFailure,
    ToolSuccess,
    to_json_object,
    to_mutable_json_object,
)

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
_ORDINAL = re.compile(r"第\s*([一二三四五六七八九十百零0-9]+)\s*(?:个|件|款|笔|单)?")
_ORIGINAL_PRODUCT_LIST = re.compile(
    r"原(?:来|先)?(?:的)?(?:清单|列表|推荐)|最初|最开始|"
    r"(?:之前|上次|先前)(?:的)?推荐|(?:原来|刚才|之前).{0,5}(?:三款|推荐)|"
    r"(?:刚才|之前|原来)(?:的)?完整(?:的)?(?:[一二两三四五六七八九十0-9]+"
    r"(?:项|件|款|个))?(?:清单|列表)|(?:完整|全部)(?:的)?(?:原|推荐)(?:清单|列表)|"
    r"换(?:过|完)?后(?:的)?(?:[一二两三四五六七八九十0-9]+(?:件|款|个))?(?:清单|列表)"
)
_CURRENT_PRODUCT_LIST = re.compile(
    r"(?:当前|现在|新的)(?:的)?(?:推荐)?(?:清单|列表)|刚(?:刚|才)?(?:比较|对比)"
)
_PRODUCT_REFERENCE_CLAUSE = re.compile(
    r"[，,。；;！!？?\n]|但是|不过|而是|而要|改看|但|请(?=查看|看|展示|展开|了解)"
)
_PRODUCT_REFERENCE_NEGATION = re.compile(r"不要|别|不看|不用|无需|不是|而非")
_QUANTITY_REQUEST = re.compile(
    r"数量(?:改成|改为|设为|为|是|到)?\s*([0-9]+|[一二两三四五六七八九十]+)|"
    r"(?<![0-9第这那一二两三四五六七八九十])([0-9]+|[一二两三四五六七八九十]+)\s*(?:件|个|副)"
)
_DEICTIC = re.compile(r"这|那|当前|刚才|刚看|选中|第|this|that|selected|second|first", re.I)
_CONSULT = re.compile(
    r"如果|假如|假设|请问|怎么|如何|能不能|可不可以|是否|能否|有没有|会不会|了吗|吗[？?]?$|"
    r"可以吗|为什么|为啥|咨询|解释|了解|how\b|explain",
    re.I,
)
_NEGATIVE = re.compile(
    r"不要|不用|不需要|无需|(?<![分特类差告性])别|不想|暂不|先不|不必|禁止|不得|不能|取消|"
    r"没(?:有)?(?:要求|让|想|打算)|不是要|并未|并非|"
    r"不(?=改|发货|发布|上架|下架|申请|退款|退货|买|加购|付款|支付|保存|提交|执行|更新|生成)|"
    r"只(?:看|查|问|咨询)|do\s+not|don't|no\s+need",
    re.I,
)
_NO_ACTION = re.compile(
    r"(?:不要|(?<!分)别|暂不|先不|不需要).{0,5}(?:执行|操作|提交|改动|动它)|"
    r"只(?:是)?(?:咨询|问问)|仅(?:查询|咨询)|只读"
)
_READ_REQUEST = re.compile(
    r"查询|查看|看看|核对|检查|统计|分析|展示|列出|搜索|推荐|比较|对比|查查|查一下|状态|进度|情况"
)
_CATALOG_OPERATIONS = {
    "create": r"(?:创建|新建|新增).{0,8}商品|create.{0,8}product",
    "update": r"改价|(?:修改|更新|调整).{0,12}(?:商品|价格|文案|标题)|商品修改|草稿修改|"
    r"(?:价格|售价|文案|标题).{0,8}(?:改为|改成|改到|修改)|update.{0,8}(?:product|price)",
    "publish": r"(?<!下)上架|(?<!取消)发布",
    "unpublish": r"下架|撤下",
    "archive": r"归档|删除商品",
}

_MUTATIONS: dict[str, WorkflowKind] = {
    "propose_cart_change": "cart_change",
    "portfolio_buy_now": "cart_change",
    "propose_catalog_change": "catalog_change",
    "propose_order_dispatch": "dispatch",
    "propose_order_dispatch_batch": "dispatch",
    "propose_image_task": "image_task",
    "prepare_aftersales_request": "aftersale_request",
}
_KINDS: dict[WorkflowKind, tuple[str, frozenset[str], EntityKind | None]] = {
    "search": (
        "挑选商品",
        frozenset({"search_products", "search_products_filtered", "list_managed_products"}),
        None,
    ),
    "product_detail": (
        "核对商品详情",
        frozenset({"get_product_detail", "get_managed_product"}),
        "product",
    ),
    "compare": (
        "比较商品",
        frozenset({"compare_products", "get_product_detail", "get_managed_product"}),
        "product",
    ),
    "quote": ("核算商品报价", frozenset({"quote_purchase_plan"}), "product"),
    "order_lookup": (
        "查询订单",
        frozenset(
            {
                "get_order",
                "get_managed_order",
                "get_aftersales_context",
                "list_customer_orders",
                "list_managed_orders",
                "get_merchant_overview",
            }
        ),
        "order",
    ),
    "tracking": (
        "查询物流进度",
        frozenset({"get_order_status", "get_order", "get_managed_order", "get_aftersales_context"}),
        "order",
    ),
    "cart_change": (
        "调整购物车",
        frozenset({"propose_cart_change", "portfolio_buy_now"}),
        "product",
    ),
    "catalog_change": ("准备商品修改", frozenset({"propose_catalog_change"}), "product"),
    "dispatch": ("准备订单发货", frozenset({"propose_order_dispatch", BATCH_TOOL}), "order"),
    "image_task": ("准备商品图片任务", frozenset({"propose_image_task"}), "product"),
    "aftersale_request": ("准备售后申请", frozenset({"prepare_aftersales_request"}), "order"),
    "refund_lookup": (
        "核查退款进度",
        frozenset({"get_managed_refund", "get_aftersales_context"}),
        "refund",
    ),
    "refund_recovery": ("继续原退款流程", frozenset({"get_managed_refund"}), "refund"),
}
_PATTERNS: tuple[tuple[WorkflowKind, str], ...] = (
    ("compare", r"比较|对比|比一下|比一比|一起比|区别|差别|哪个更|哪款更|compare"),
    ("quote", r"报价|小计|总价|合计"),
    ("refund_lookup", r"退款"),
    ("refund_recovery", r"恢复.{0,8}退款|重试.{0,8}原退款|继续原退款流程"),
    ("tracking", r"物流|快递|运单|发货了吗|送到哪|配送|送达|tracking"),
    ("product_detail", r"详情|参数|规格|多少钱|售价|价格|how much"),
    (
        "cart_change",
        r"(?:加入|添加到|放进|加到|加|移出|移除|删除|清空).{0,10}购物车|加购|"
        r"购物车.{0,12}(?:数量|设为|改为|移除|删除|去掉|清空|提案|修改)|准备购物车(?:变更|修改)?提案",
    ),
    (
        "catalog_change",
        r"(?:修改|更新|调整).{0,12}(?:商品|价格|文案|标题)|(?:价格|售价|文案|标题).{0,8}(?:改为|改成|改到|修改)|改价|上架|下架|发布商品|保存草稿|草稿修改",
    ),
    ("dispatch", r"发货"),
    ("image_task", r"生成.{0,8}(?:图片|主图)|(?:图片|主图).{0,8}(?:生成|编辑|换成)|出图"),
    (
        "aftersale_request",
        r"申请.{0,8}(?:退款|退货|售后)|(?:准备|提交|办理).{0,8}(?:售后申请|退货申请|退款申请)|"
        r"(?:准备|拟定|起草).{0,8}售后(?:提案|草稿|方案)|"
        r"办理.{0,8}(?:退款|退货|售后)|(?:帮我|我要|我想|请|准备).{0,5}(?:退款|退货)",
    ),
    (
        "search",
        r"推荐|挑选|选购|浏览|搜索|找.{0,10}(?:商品|耳机|键盘)|在售|全部商品|商品草稿|草稿商品",
    ),
    ("order_lookup", r"订单|这单|这笔"),
)

_READ_INTENTS: dict[str, WorkflowKind | None] = {
    "browse_catalog": "search", "recommend": "search", "revise_recommendation": "search",
    "explain_recommendation": None, "compare": "compare",
    "product_detail": "product_detail", "quote": "quote",
}
_SHOPPING_READ_KINDS = frozenset({"search", "product_detail", "compare", "quote"})
_RECENT_RECOMMENDATION_PAIR = re.compile(
    r"\s*(?:请\s*|帮我\s*)?(?:比较|对比|比一比|比一下)\s*"
    r"(?:一下\s*)?(?:你)?刚(?:刚|才)?推荐的(?:这|那)?(?:两|二|2)(?:款|件|个)(?:商品|产品)?"
    r"\s*[。！!？?]?\s*\Z",
)
_READ_TOOL_KIND: dict[str, WorkflowKind] = {
    "search_products": "search", "search_products_filtered": "search",
    "get_product_detail": "product_detail", "compare_products": "compare",
    "quote_purchase_plan": "quote",
}


def workflow_status(steps: tuple[WorkflowStep, ...]) -> WorkflowStatus:
    statuses = {s.status for s in steps}
    for value in ("running", "needs_input", "needs_confirmation", "pending", "failed"):
        if value in statuses:
            return value
    return "cancelled" if statuses == {"cancelled"} else "completed"


def ordinal_index(value: str) -> int | None:
    if value.isascii() and value.isdecimal():
        return int(value) - 1 if 0 < int(value) <= 1000 else None
    digits = {c: i + 1 for i, c in enumerate("一二三四五六七八九")}
    if value in digits:
        return digits[value] - 1
    if value == "十":
        return 9
    if value.startswith("十") and value[1:] in digits:
        return 9 + digits[value[1:]]
    if value == "二十":
        return 19
    return None


def product_ordinal_position(message: str, size: int) -> tuple[bool, int | None]:
    """Resolve a position only within the supplied bounded product list."""
    found, position = bounded_product_position(message, size)
    if found and _product_list_scope(message) == 'ambiguous':
        return True, None
    return found, position


def _comparison_ordinal_order(message: str, size: int) -> tuple[int, ...] | None:
    """Bind participants and explicit ordering after the comparison goal is checked."""
    positions = sorted([*_PRODUCT_ORDINAL.finditer(message),
                        *_RELATIVE_PRODUCT_ORDINAL.finditer(message)], key=lambda m: m.start())
    indices = [product_ordinal_position(match.group(), size)[1] for match in positions]
    if None in indices:
        return None
    participants = tuple(dict.fromkeys(cast(int, index) for index in indices))
    if not 2 <= len(participants) <= 4:
        return None
    # First find the complete participant enumeration. Later ordering clauses
    # may put the ordinal before or after their ordering language; no rendering
    # verb whitelist should silently turn 列出/把...列出来 into a different order.
    seen: set[int] = set()
    enumeration_end = 0
    for match, position in zip(positions, indices, strict=True):
        seen.add(cast(int, position))
        if len(seen) == len(participants):
            enumeration_end = match.end()
            break
    anchors = []
    for clause in re.finditer(r'[^，。；;,.!?？\n]+', message):
        cue = re.search(r'首先|先(?!前)|顺序|次序|依次|排列|排序', clause.group())
        if cue is None or clause.start() + cue.start() < enumeration_end:
            continue
        start = max(clause.start(), enumeration_end)
        if any(start <= match.start() < clause.end() for match in positions):
            anchors.append(start)
    orders: list[tuple[int, ...]] = []
    for index, start in enumerate(anchors):
        end = anchors[index + 1] if index + 1 < len(anchors) else len(message)
        order = tuple(dict.fromkeys(cast(int, position) for match, position in zip(
            positions, indices, strict=True,
        ) if start <= match.start() < end))
        if set(order) != set(participants):
            return None
        orders.append(order)
    if orders and any(order != orders[0] for order in orders):
        return None
    if orders:
        return orders[0]
    # Without a recognized ordering declaration, a contradictory complete
    # restatement is unresolved. Clarify instead of overwriting a possibly
    # correct model order with the first enumeration.
    later = tuple(cast(int, index) for match, index in zip(positions, indices, strict=True)
                  if match.start() >= enumeration_end)
    size_ = len(participants)
    if any(later[start:start + size_] != participants
           for start in range(0, len(later) - size_ + 1, size_)):
        return None
    return participants


def _product_list_scope(message: str) -> Literal["original", "current", "ambiguous"] | None:
    """Use requested reference clauses; background mentions cannot override them."""
    active: set[Literal["original", "current"]] = set()
    contextual: set[Literal["original", "current"]] = set()
    for clause in _PRODUCT_REFERENCE_CLAUSE.split(message):
        scopes: set[Literal["original", "current"]] = set()
        for scope, pattern in (
            ("original", _ORIGINAL_PRODUCT_LIST), ("current", _CURRENT_PRODUCT_LIST),
        ):
            for anchor in pattern.finditer(clause):
                if not _PRODUCT_REFERENCE_NEGATION.search(clause[:anchor.start()]):
                    scopes.add(cast(Literal["original", "current"], scope))
        if not scopes:
            continue
        contextual.update(scopes)
        if (
            _PRODUCT_ORDINAL.search(clause)
            or _RELATIVE_PRODUCT_ORDINAL.search(clause)
            or re.search(r"查看|看看|看一下|看|展开|展示|了解|选择|选中|选定", clause)
        ):
            active.update(scopes)
    resolved = active or contextual
    return "ambiguous" if len(resolved) > 1 else next(iter(resolved), None)


def original_product_list_requested(message: str) -> bool:
    """An actionable original-list anchor overrides a later comparison subset."""
    return _product_list_scope(message) == "original"


def _entity_ids(kind: EntityKind, message: str) -> tuple[str, ...]:
    scoped: list[str] = []
    for match in _UUID.finditer(message):
        prefix = re.split(r"[，,。；;]", message[: match.start()])[-1][-40:]
        mentions = tuple(re.finditer(r"商品|product|订单|order|退款|refund|售后", prefix, re.I))
        named_kind = None
        if mentions:
            word = mentions[-1].group().lower()
            named_kind = (
                "product"
                if word in {"商品", "product"}
                else "order"
                if word in {"订单", "order"}
                else "aftersale"
                if word == "售后"
                else "refund"
            )
        if named_kind is None or named_kind == kind:
            scoped.append(match.group())
    return tuple(dict.fromkeys(scoped))


def _read_only_clause(clause: str) -> bool:
    if _NEGATIVE.search(clause) or _CONSULT.search(clause):
        return True
    reads = tuple(_READ_REQUEST.finditer(clause))
    actions = tuple(re.finditer(r"准备|申请|修改|改成|改为|安排|加入|加购|执行", clause))
    return bool(reads and not (actions and actions[-1].start() > reads[-1].start()))


def _prohibited_catalog_operations(clause: str) -> set[str]:
    conversion = re.search(r"(?:不要|别)把.{0,40}?(?:做成|改成|变成|当成)(.*)", clause)
    prohibited = conversion.group(1) if conversion is not None else clause
    return {
        op for op, pattern in _CATALOG_OPERATIONS.items() if re.search(pattern, prohibited, re.I)
    }


def _cancels_task(message: str) -> bool:
    return bool(
        re.search(
            r"取消.{0,8}任务|先别继续|不做了|(?:任务|提案|方案|草稿).{0,4}(?:不需要|不用|不要|不想要)了",
            message,
        )
        or re.fullmatch(r"\s*(?:不要了|不需要了|不用了|不想要了)[。.!！]?\s*", message)
    )


def _same_target(first: UiEntity | None, second: UiEntity | None) -> bool:
    return (first is None and second is None) or bool(
        first is not None
        and second is not None
        and first.kind == second.kind
        and first.id == second.id
    )


class InteractionDecision:
    def __init__(
        self,
        message: str,
        mode: TaskMode | None,
        references: SessionReferences,
        *,
        ui_context: UiContext | None = None,
        workflow: WorkflowPlan | None = None,
        workflow_goal: str | None = None,
        read_product_ordinals: bool = False,
        synthetic_dispatch: bool = False,
        recent_recommendation_pair: tuple[UUID, ...] | None = None,
    ) -> None:
        message = message.partition("\n\n附件：")[0]
        message = resume_supplement(message, workflow)
        self.message, self.mode, self.references = message, mode, references
        self.ui_context, self.workflow = ui_context, workflow
        self._recent_recommendation_pair = recent_recommendation_pair
        self.workflow_goal = workflow_goal
        self._read_product_ordinals = False
        self._ambiguous: EntityKind | None = None
        self._calls: dict[str, ToolCallRequest] = {}
        self._observations: tuple[ToolExecutionResult, ...] = ()
        self._steps = list(workflow.steps) if workflow is not None else []
        self._overflow = bool(
            workflow
            and workflow.clarification
            and workflow.clarification.startswith("一次最多处理12项")
        )
        self._requested_step_count = len(self._steps)
        self._explicit_preparation = any(
            re.search(r"(?:准备|保存|拟定|起草|先存|只存).{0,40}(?:提案|草稿|方案|申请)", clause)
            and not _read_only_clause(clause)
            for clause in self._clauses()
        )
        card_resume = workflow is not None and message == f"继续处理原任务：{workflow.title}"
        self._amendment = not card_resume and any(
            re.search(r"改为|改成|设成|修改|调整|重新准备|换成", clause)
            and not _read_only_clause(clause)
            for clause in self._clauses()
        )
        self.catalog_operations = self._catalog_operations()
        self._inherited_mutations: frozenset[str] = frozenset()
        self._requested_mutations: frozenset[str] = frozenset()
        if workflow is not None and workflow_goal:
            previous = InteractionDecision(workflow_goal, mode, SessionReferences())
            self._inherited_mutations = previous._requested_mutations
            self.catalog_operations = self.catalog_operations | previous.catalog_operations
            for clause in self._clauses():
                if _NEGATIVE.search(clause):
                    self.catalog_operations = (
                        self.catalog_operations - _prohibited_catalog_operations(clause)
                    )
        # Batch authority is granted only after the owned dispatch context and
        # current amendment are checked below, never by general keyword discovery.
        policy_only = mode == "aftersales" and is_policy_query(message)
        if not policy_only:
            self._requested_mutations = self._authorized_mutations() - {BATCH_TOOL}
        self._conditional_goal = (workflow_goal or message).partition("\n\n附件：")[0]
        self._conditional = bool(
            re.search(r"如果|假如|只有.{0,20}才|等.{0,16}(?:成功|完成)后", self._conditional_goal)
        )
        self.mutations = frozenset() if self._conditional else self._requested_mutations
        self._read_product_ordinals = read_product_ordinals and not self._requested_mutations
        self.semantic_read_authority = (
            self._read_product_ordinals and mode == "shopping" and workflow is None
        )
        self._read_intent: str | None = None
        self._read_scope: str | None = None
        self._read_goal_evidence: tuple[tuple[WorkflowKind, str], ...] = ()
        self._read_call_goals: dict[str, str] = {}
        self.dispatch: DispatchDecision | None = None
        if not self.semantic_read_authority and not policy_only:
            self._discover()
        dispatch_preparation_allowed = self._dispatch_preparation_allowed()
        if synthetic_dispatch and (
            (workflow is not None and workflow.task_mode == "merchant_ops"
            and any(step.kind == "dispatch" for step in workflow.steps))
            or "propose_order_dispatch" in self._requested_mutations
            or (self._explicit_preparation and "发货" in message
                and dispatch_preparation_allowed)
        ):
            self.mode = "merchant_ops"
            self.dispatch = DispatchDecision(
                message, workflow=workflow, goal=workflow_goal, ui=ui_context,
                preparation_allowed=dispatch_preparation_allowed,
            )
            # Keep independent owned goals, replacing dispatch slots rather than appending reads.
            original_steps = list(workflow.steps) if workflow else self._steps
            if not re.search(
                r"(?:查询|查看|核对|检查).{0,8}(?:物流|运单|快递)", workflow_goal or message,
            ):
                original_steps = [step for step in original_steps if step.kind != "tracking"]
            self._steps = self.dispatch.steps(original_steps)
            self._requested_mutations = frozenset(
                {name for name in self._requested_mutations
                 if name not in {"propose_order_dispatch", BATCH_TOOL}}
                | ({BATCH_TOOL} if dispatch_preparation_allowed else set())
            )
            self.mutations = frozenset() if self._conditional else self._requested_mutations

    def confirm_read_intent(
        self, intent: str | None, *, goals: object = None, answer_scope: str | None = None,
        requested_tool: str | None = None,
    ) -> None:
        """Replace read guesses with the validated current dialogue decision.

        An optional compound plan reuses interaction.goals. It is checked in full
        before changing the plan and can never enable a business operation.
        """
        if not self.semantic_read_authority:
            return
        if answer_scope == "constraints" and requested_tool is not None:
            # Validate before changing the plan: the caller only rolls back dialogue metadata.
            raise ValueError(
                "dialogue.answer_scope=constraints conflicts with a tool request. "
                "If the current user only asks to review requirements, answer without tools. "
                "If the task needs products or reads, use recommendations (or null) and "
                "the matching read goal; do not replace the user's task with a condition summary."
            )
        if answer_scope == "recommendations":
            answer_scope = None
        if intent not in _READ_INTENTS:
            raise ValueError("A current shopping read intent is required")
        if isinstance(goals, Mapping) and not goals:
            # Older callers sent an empty optional advisory object. It declares
            # no plan; the validated dialogue intent still supplies authority.
            goals = None
        primary = None if answer_scope == "constraints" else _READ_INTENTS[intent]
        if (goals is None and self._read_scope == answer_scope and self._read_intent is not None
                and (self._read_intent == intent or (
                    primary is not None
                    and any(kind == primary for kind, _ in self._read_goal_evidence)
                ))):
            self._read_intent = intent
            return
        if goals is None and any(id_ in self._calls for id_ in self._read_call_goals):
            declared = {kind for kind, _ in self._read_goal_evidence}
            if primary in declared or (
                answer_scope == 'constraints' and 'search' in declared
                and intent in {'recommend', 'revise_recommendation'}
            ):
                # Scope may narrow the terminal claims, never erase completed reads.
                # A compound plan may move to a phase it already declared.
                self._read_intent = intent
                self._read_scope = answer_scope
                return
            raise ValueError(
                'Keep the complete confirmed read plan after a goal has executed; '
                'a supporting lookup cannot replace the current user task. '
                'If hard specifications lack evidence, answer unknown for the original task.'
            )
        validated: list[tuple[WorkflowKind, str]] = []
        if goals is not None:
            if not isinstance(goals, Mapping) or set(goals) != {"goals"}:
                raise ValueError("interaction must contain current read goals")
            rows = goals["goals"]
            if not isinstance(rows, (list, tuple)) or len(rows) > 8:
                raise ValueError("interaction.goals must be at most eight read goals")
            for goal in rows:
                if not isinstance(goal, Mapping) or set(goal) != {"kind", "evidence"}:
                    raise ValueError("Each read goal requires kind and current evidence")
                kind, evidence = goal["kind"], goal["evidence"]
                if (not isinstance(kind, str) or kind not in _SHOPPING_READ_KINDS
                        or not isinstance(evidence, str) or not evidence.strip()
                        or len(evidence) > 160 or evidence not in self.message):
                    raise ValueError("Read goals require a read kind and an exact current quote")
                item = (cast(WorkflowKind, kind), evidence)
                if item in validated:
                    raise ValueError("Duplicate read goals")
                validated.append(item)
            if (primary is None and validated) or (
                primary is not None and primary not in {kind for kind, _ in validated}
            ):
                raise ValueError(
                    "interaction.goals must agree with dialogue.intent and answer_scope"
                )
        elif primary is not None:
            validated.append((primary, self.message))
        if tuple(validated) == self._read_goal_evidence and self._read_scope == answer_scope:
            self._read_intent = intent
            return
        if goals is not None and any(id_ in self._calls for id_ in self._read_call_goals):
            raise ValueError("Keep the complete confirmed read plan after a goal has executed")
        steps: list[WorkflowStep] = []
        self._ambiguous = None
        for kind, evidence in validated:
            title, _, entity_kind = _KINDS[kind]
            target = None if kind in {"search", "compare", "quote"} else self.target(
                entity_kind, text=evidence,
            )
            steps.append(WorkflowStep(id=f"step-{len(steps) + 1}", kind=kind,
                                      title=title, target=target))
        self._steps = steps
        self._read_goal_evidence = tuple(validated)
        self._read_intent = intent
        self._read_scope = answer_scope
        self._read_call_goals.clear()
        self._requested_step_count = len(steps)
        self._overflow = False

    @property
    def read_intent_confirmed(self) -> bool:
        return self._read_intent is not None

    def read_target(self, kind: WorkflowKind) -> UiEntity | None:
        """The target already resolved from this goal's own current evidence."""
        if not self.semantic_read_authority:
            return self.target(_KINDS[kind][2])
        targets = {step.target for step in self._steps if step.kind == kind and step.target}
        return next(iter(targets)) if len(targets) == 1 else None

    def _read_goal(self, request: ToolCallRequest) -> WorkflowStep | None:
        if not self.semantic_read_authority:
            return None
        if (id_ := self._read_call_goals.get(request.tool_call_id)) is not None:
            return next((step for step in self._steps if step.id == id_), None)
        kind = _READ_TOOL_KIND.get(request.name)
        matching = [step for step in self._steps if step.kind == kind]
        completed = {
            self._read_call_goals[item.tool_call_id]
            for item in self._observations
            if isinstance(item, ToolSuccess) and item.tool_call_id in self._read_call_goals
            and isinstance(item.output, Mapping) and item.output.get("found") is not False
            and item.output.get("status") not in {"not_found", "forbidden", "error"}
        }
        return next((step for step in matching if step.id not in completed),
                    matching[-1] if matching else None)

    def _clauses(self) -> list[str]:
        clauses = [
            s.strip()
            for s in re.split(
                r"[，,。；;！!？?\n]|(?:然后|同时|另外|再帮我|再把|但是|不过|但)", self.message
            )
            if s.strip()
        ]
        parts: list[str] = []
        for clause in clauses:
            negative = _NEGATIVE.search(clause)
            if (
                negative is not None
                and negative.start() > 0
                and re.search(
                    r"准备|保存|拟定|起草|先存|只存|修改|改为|改成", clause[: negative.start()]
                )
            ):
                parts.extend(
                    (clause[: negative.start()].strip(), clause[negative.start() :].strip())
                )
            else:
                parts.append(clause)
        return parts

    def _commit_only_prohibition(self, clause: str) -> bool:
        return bool(
            self._explicit_preparation
            and _NEGATIVE.search(clause)
            and re.search(r"执行|登记发货|提交", clause)
            and not re.search(r"准备|提案|草稿|方案|申请", clause)
        )

    def _dispatch_preparation_allowed(self) -> bool:
        """Current restrictions override an owned workflow's preparation intent."""
        # Older controls appended this operation echo after the user's amendment.
        # It describes selected rows; it cannot override an explicit refusal or
        # turn a question/read into permission to save proposals.
        clauses = [clause for clause in self._clauses() if not re.fullmatch(
            r"为选中的\s*\d+\s*笔订单准备发货提案", clause,
        )]
        preparation = any(
            re.search(r"(?:准备|保存|拟定|起草).{0,40}(?:提案|草稿|方案)|重新准备", clause)
            and not _read_only_clause(clause) for clause in clauses
        )
        preparation_only = any(
            re.search(r"只(?:先)?(?:准备|保存|拟定|起草).{0,40}(?:提案|草稿|方案)", clause)
            and not _read_only_clause(clause) for clause in clauses
        )
        if _cancels_task(self.message):
            return False
        for clause in clauses:
            if _CONSULT.search(clause):
                return False
            negative = _NEGATIVE.search(clause) or re.search(
                r"不(?:准备|保存|拟定|起草|发货)", clause,
            )
            if negative:
                if re.search(r"准备|提案|草稿|方案|申请", clause):
                    return False
                if preparation and re.search(r"实际|直接|登记|执行|提交|确认", clause):
                    continue
                if preparation_only and "发货" in clause:
                    continue
                if (_NO_ACTION.search(clause)
                        or re.search(r"发货|操作|执行|提交|继续|办理|安排", clause)
                        or re.fullmatch(
                            r"(?:先|暂时|暂且)?(?:不要|不用|别|不需要)(?:了)?", clause)):
                    return False
            if re.search(r"只(?:看|查|问|浏览|读)|仅(?:查看|查询|咨询)|只给建议", clause):
                return False
            if not preparation and (
                _READ_REQUEST.search(clause) or re.search(r"^(?:先|仅)?看(?:订单|第)", clause)
            ):
                return False
        return True

    def _authorized_mutations(self) -> frozenset[str]:
        if (_NO_ACTION.search(self.message) and not self._explicit_preparation) or _cancels_task(
            self.message
        ):
            return frozenset()
        allowed: set[str] = set(self._inherited_mutations)
        if (
            self.mode == "aftersales"
            and self.references.last_turn_intent == "aftersale_request"
            and self.references.pending_question == "reason"
            and not (_NEGATIVE.search(self.message) or _CONSULT.search(self.message))
        ):
            allowed.add("prepare_aftersales_request")
        clauses = self._clauses()
        for clause in clauses:
            for kind, pattern in _PATTERNS:
                if kind not in _MUTATIONS.values() or not re.search(pattern, clause, re.I):
                    continue
                names = {name for name, candidate in _MUTATIONS.items() if candidate == kind}
                if kind == "catalog_change":
                    continue
                names.discard("portfolio_buy_now")
                if self._commit_only_prohibition(clause):
                    continue
                if _read_only_clause(clause):
                    allowed.difference_update(names)
                else:
                    allowed.update(names)
        if self.catalog_operations:
            allowed.add("propose_catalog_change")
        if parse_purchase_intent(self.message) is not None and not (
            _NEGATIVE.search(self.message) or _CONSULT.search(self.message)
        ):
            allowed.add("portfolio_buy_now")
        for clause in clauses:
            if re.search(r"只(?:看|查|问|浏览|读)|仅(?:查看|查询|咨询)|只给建议", clause):
                allowed.clear()
            if not _NEGATIVE.search(clause):
                continue
            if self.mode == "aftersales" and re.search(
                r"(?:准备|保存|拟定|起草).{0,40}(?:提案|草稿|方案|申请)", clause,
            ):
                allowed.discard("prepare_aftersales_request")
            for pattern, name in (
                (r"买|购买|下单|付(?:款|钱)|支付|buy|pay", "portfolio_buy_now"),
                (r"购物车|加购|加入|cart", "propose_cart_change"),
                (r"退款|退货|售后|申请|return|refund", "prepare_aftersales_request"),
                (r"发货|dispatch", "propose_order_dispatch"),
                (r"图片|主图|出图|image", "propose_image_task"),
            ):
                if re.search(pattern, clause, re.I):
                    if name != "portfolio_buy_now" and self._commit_only_prohibition(clause):
                        continue
                    allowed.discard(name)
        if not self.catalog_operations:
            allowed.discard("propose_catalog_change")
        # Continue the original confirmation; a conversational 'continue' never
        # creates a second proposal or silently revises an immutable one.
        if self.workflow is not None and not self._amendment:
            actionable = {
                s.kind
                for s in self.workflow.steps
                if s.proposal is None and s.status not in {"completed", "cancelled"}
            }
            allowed = {name for name in allowed if _MUTATIONS.get(name) in actionable}
        if self.workflow is not None and any(
            s.operation == "purchase" and s.target is not None and s.target.kind == "order"
            for s in self.workflow.steps
        ):
            allowed.discard("portfolio_buy_now")
        return frozenset(allowed)

    def activate(self, observations: tuple[ToolExecutionResult, ...]) -> frozenset[str]:
        self._observations = observations
        if self.dispatch is not None:
            self.dispatch.observe(observations)
            self._steps = self.dispatch.steps(self._steps)
        if self._overflow:
            self.mutations = frozenset()
            return self.mutations
        met = not self._conditional
        if self._conditional and re.search(r"退款.{0,5}成功", self._conditional_goal):
            selected_refund = self.target("refund", text=self._conditional_goal)
            if self.workflow is not None:
                original_targets = tuple(
                    s.target
                    for s in self.workflow.steps
                    if s.kind.startswith("refund_")
                    and s.target is not None
                    and s.target.kind == "refund"
                )
                if len({target.id for target in original_targets}) == 1:
                    selected_refund = original_targets[0]
            met = any(
                isinstance(result, ToolSuccess)
                and result.tool_name == "get_managed_refund"
                and isinstance(result.output, Mapping)
                and result.output.get("state") == "succeeded"
                and selected_refund is not None
                and str(result.output.get("refund_id")) == str(selected_refund.id)
                for result in observations
            )
        self.mutations = self._requested_mutations if met else frozenset()
        return self.mutations

    def _catalog_operations(self) -> frozenset[str]:
        if re.search(r"只读", self.message) or (
            _NO_ACTION.search(self.message) and not self._explicit_preparation
        ):
            return frozenset()
        operations: set[str] = set()
        for clause in self._clauses():
            if _read_only_clause(clause):
                operations.difference_update(_prohibited_catalog_operations(clause))
                continue
            for operation, pattern in _CATALOG_OPERATIONS.items():
                if re.search(pattern, clause, re.I):
                    operations.add(operation)
        return frozenset(operations)

    @property
    def compound(self) -> bool:
        return len(self._steps) > 1

    @property
    def has_requested_mutations(self) -> bool:
        """Conditional writes remain writes while their prerequisites are pending."""
        return bool(self._requested_mutations)

    def record_request(self, request: ToolCallRequest) -> None:
        self._calls[request.tool_call_id] = request
        if self.dispatch is not None:
            self.dispatch.record_request(request)

    @property
    def comparison_requests(self) -> tuple[ToolCallRequest, ...]:
        """The actual authorized queries, after UI/reference resolution."""
        return tuple(r for r in self._calls.values() if r.name == "compare_products")

    def _discover(self) -> None:
        goals: list[tuple[WorkflowKind, str]] = []
        for clause in self._clauses():
            found: list[tuple[int, WorkflowKind]] = []
            for kind, pattern in _PATTERNS:
                match = re.search(pattern, clause, re.I)
                if match is None:
                    continue
                if (
                    kind == "tracking"
                    and "propose_order_dispatch" in self._requested_mutations
                    and re.match(
                        r"^(?:承运商|快递(?:公司)?|运单(?:号)?|carrier|tracking_number)",
                        clause,
                        re.I,
                    )
                    and not re.search(r"查|哪|状态|进度|是否|怎么|如何|核对|看看", clause)
                ):
                    continue
                if (
                    kind not in _MUTATIONS.values()
                    and _NEGATIVE.search(clause)
                    and not _READ_REQUEST.search(clause)
                ):
                    continue
                if kind in _MUTATIONS.values() and (
                    _read_only_clause(clause)
                    or not any(_MUTATIONS[n] == kind for n in self._requested_mutations)
                ):
                    continue
                found.append((match.start(), kind))
            kinds = [k for _, k in sorted(found)]
            if "aftersale_request" in kinds:
                kinds = [k for k in kinds if k not in {"refund_lookup", "order_lookup"}]
            elif "refund_lookup" in kinds:
                kinds = [k for k in kinds if k != "order_lookup"]
            if "refund_recovery" in kinds:
                kinds = [k for k in kinds if k != "refund_lookup"]
            if "dispatch" in kinds or "tracking" in kinds:
                kinds = [k for k in kinds if k != "order_lookup"]
            if "catalog_change" in kinds or "compare" in kinds or "quote" in kinds:
                kinds = [k for k in kinds if k != "product_detail"]
            goals.extend((kind, clause) for kind in kinds)
        if "portfolio_buy_now" in self.mutations and not any(k == "cart_change" for k, _ in goals):
            goals.append(("cart_change", self.message))
        if (
            not goals
            and not self._steps
            and self.ui_context
            and (self.ui_context.selection or self.ui_context.candidates)
            and _DEICTIC.search(self.message)
        ):
            entities = self.ui_context.selection or self.ui_context.candidates
            entity_kind: EntityKind | None = entities[0].kind
            inferred: WorkflowKind = (
                "refund_lookup"
                if entity_kind == "refund"
                else "product_detail"
                if entity_kind == "product"
                else "order_lookup"
            )
            goals.append((inferred, self.message))
        for kind, clause in goals:
            title, _, entity_kind = _KINDS[kind]
            selected = (
                tuple(e for e in self.ui_context.selection if e.kind == entity_kind)
                if self.ui_context
                else ()
            )
            bulk = (
                len(selected) > 1
                and kind not in {"compare", "quote"}
                and bool(re.search(r"这两|这几|都|分别|全部选中|both|each", clause, re.I))
            )
            ordinals = tuple(_ORDINAL.finditer(self.message))
            ordinal_kind: EntityKind | None = None
            if len(ordinals) == 1:
                ordinal_text = next((part for part in self._clauses() if _ORDINAL.search(part)), "")
                ordinal_kind = (
                    "order"
                    if re.search(r"订单|[笔单]", ordinal_text)
                    else "refund"
                    if "退款" in ordinal_text
                    else "product"
                    if re.search(r"商品|产品|件|款|价格|参数|售价", ordinal_text)
                    else entity_kind
                )
            targets = (
                selected
                if bulk
                else (None,)
                if kind in {"compare", "quote"}
                else (
                    self.target(
                        entity_kind,
                        text=self.message
                        if (
                            (
                                self._read_product_ordinals
                                and entity_kind == "product"
                                and product_ordinal_position(self.message, 0)[0]
                                and not _entity_ids("product", clause)
                            )
                            or (
                                _ORDINAL.search(clause) is None
                                and len(ordinals) == 1
                                and entity_kind == ordinal_kind
                            )
                        )
                        else clause,
                    ),
                )
            )
            operations: tuple[str | None, ...] = (None,)
            if kind == "catalog_change":
                operations = tuple(
                    op
                    for op in self.catalog_operations
                    if re.search(_CATALOG_OPERATIONS[op], clause, re.I)
                )
            elif kind == "cart_change" and "portfolio_buy_now" in self.mutations:
                operations = ("purchase",)
                title = "购买商品"
            for target in targets:
                for operation in operations:
                    if any(
                        s.kind == kind
                        and _same_target(s.target, target)
                        and s.operation == operation
                        for s in self._steps
                    ):
                        continue
                    self._steps.append(
                        WorkflowStep(
                            id=f"step-{len(self._steps) + 1}"
                            + (
                                "-amendment"
                                if self.workflow is not None
                                and self._amendment
                                and kind in _MUTATIONS.values()
                                else ""
                            ),
                            kind=kind,
                            title=title,
                            target=target,
                            operation=operation,
                        )
                    )
        if self.workflow is not None and self._amendment:
            original_ids = {s.id for s in self.workflow.steps}
            self._steps = [
                step.model_copy(
                    update={
                        "status": "cancelled",
                        "detail": "未提交的旧修正已由本次修正替代。",
                        "action": None,
                    }
                )
                if step.id in original_ids
                and step.id.endswith("-amendment")
                and step.proposal is None
                and step.status not in {"completed", "cancelled"}
                and any(_MUTATIONS[name] == step.kind for name in self._requested_mutations)
                else step
                for step in self._steps
            ]
            for original in self.workflow.steps:
                if (
                    original.proposal is None
                    or original.status == "cancelled"
                    or not any(
                        _MUTATIONS[name] == original.kind for name in self._requested_mutations
                    )
                ):
                    continue
                target = self.target(_KINDS[original.kind][2]) or original.target
                if any(
                    s.id not in original_ids
                    and s.kind == original.kind
                    and _same_target(s.target, target)
                    and s.operation == original.operation
                    for s in self._steps
                ):
                    continue
                self._steps.append(
                    original.model_copy(
                        update={
                            "id": f"step-{len(self._steps) + 1}-amendment",
                            "title": original.title[:90] + "（本次修正）",
                            "target": target,
                            "status": "pending",
                            "proposal": None,
                            "action": None,
                            "detail": None,
                            "missing_fields": (),
                        }
                    )
                )
        if _cancels_task(self.message):
            self._steps = [
                step.model_copy(
                    update={
                        "status": "cancelled",
                        "detail": "已停止尚未提交的步骤。",
                        "action": None,
                    }
                )
                if step.proposal is None
                and step.status != "completed"
                and not (
                    step.operation == "purchase" and step.target and step.target.kind == "order"
                )
                else step
                for step in self._steps
            ]
        self._requested_step_count = len(self._steps)
        self._overflow = self._overflow or self._requested_step_count > 12
        self._steps = self._steps[:12]

    @property
    def task_modes(self) -> tuple[TaskMode, ...]:
        if "portfolio_buy_now" in self.mutations and (
            self.mode is None
            or (
                self.workflow is not None
                and any(s.operation == "purchase" for s in self.workflow.steps)
            )
        ):
            return ()
        modes: set[TaskMode] = {self.mode} if self.mode else set()
        for step in self._steps:
            if self.mode == "merchant_ops" and step.kind in {
                "search",
                "product_detail",
                "order_lookup",
                "tracking",
            }:
                modes.add("merchant_ops")
                continue
            if step.kind in {"catalog_change", "dispatch", "image_task", "refund_recovery"} or (
                step.kind.startswith("refund_")
                and self.ui_context is not None
                and self.ui_context.page in {"refund-reviews", "merchant-aftersales"}
            ):
                modes.add("merchant_ops")
            elif step.kind in {"order_lookup", "tracking", "aftersale_request", "refund_lookup"}:
                modes.add("aftersales")
            else:
                modes.add("shopping")
        return tuple(m for m in ("shopping", "aftersales", "merchant_ops") if m in modes)

    def needs_order_number_lookup(self, observations: tuple[ToolExecutionResult, ...]) -> bool:
        selected = (
            tuple(e for e in self.ui_context.selection if e.kind == "order")
            if self.ui_context
            else ()
        )
        if (
            not selected
            or self.mode != "aftersales"
            or re.search(
                r"(?:订单(?:号)?|order)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9_-]{2,79})",
                self.message,
                re.I,
            )
        ):
            return False
        return not all(
            any(
                isinstance(result, ToolSuccess)
                and result.tool_name in {"get_aftersales_context", "get_order"}
                and isinstance(result.output, Mapping)
                and str(result.output.get("order_id")) == str(order.id)
                and isinstance(result.output.get("order_no"), str)
                for result in observations
            )
            for order in selected
        )

    def target(self, kind: EntityKind | None, *, text: str | None = None) -> UiEntity | None:
        if kind is None:
            return None
        if kind == "order" and self.dispatch is not None:
            selected_ids = self.dispatch.context.selected_order_ids
            return UiEntity(kind="order", id=selected_ids[0]) if len(selected_ids) == 1 else None
        message = self.message if text is None else text
        explicit = _entity_ids(kind, message)
        if len(explicit) == 1:
            # A single explicit identifier is re-authorized by the corresponding
            # business reader. Never substitute the UI selection for it.
            return UiEntity(kind=kind, id=UUID(explicit[0]))
        if explicit:
            return None
        context = self.ui_context
        if kind == "product" and self._read_product_ordinals:
            candidates = tuple(
                entity for entity in context.candidates if entity.kind == "product"
            ) if context is not None else ()
            has_ui_products = bool(candidates) or bool(
                context and any(entity.kind == "product" for entity in context.selection)
            )
            ids = (
                tuple(entity.id for entity in candidates)
                if has_ui_products
                else self.references.candidate_product_ids
            )
            found, index = product_ordinal_position(message, len(ids))
            if found:
                truncated = (
                    bool(context and context.truncated and (
                        not context.candidates_prefix or _RELATIVE_PRODUCT_ORDINAL.search(message)
                    )) if has_ui_products else self.references.candidates_truncated
                )
                if truncated or index is None:
                    self._ambiguous = kind
                    return None
                return UiEntity(kind="product", id=ids[index])
            if re.search(r"之前选|原来选|原先选", message):
                selected_id = self.references.selected_product_id
                if selected_id is None:
                    self._ambiguous = kind
                    return None
                return UiEntity(kind="product", id=selected_id)
        if context is not None:
            candidates = tuple(e for e in context.candidates if e.kind == kind)
            if context.truncated and re.search(r"最后(?:一)?(?:个|件|款|笔|单)", message):
                self._ambiguous = kind
                return None
            ordinal = _ORDINAL.search(message)
            has_selection = any(e.kind == kind for e in context.selection)
            if ordinal is not None and (candidates or has_selection):
                raw = ordinal.group(1)
                index = ordinal_index(raw)
                if (
                    (context.truncated and not context.candidates_prefix)
                    or index is None
                    or index >= len(candidates)
                ):
                    self._ambiguous = kind
                    return None
                return candidates[index]
            selected = tuple(e for e in context.selection if e.kind == kind)
            if len(selected) == 1:
                return selected[0]
            if len(selected) > 1 and _DEICTIC.search(self.message):
                self._ambiguous = kind
                return None
            if _DEICTIC.search(self.message) and len(candidates) == 1 and not context.truncated:
                return candidates[0]
            if _DEICTIC.search(self.message) and candidates:
                self._ambiguous = kind
                return None
        if kind == "product":
            ordinal = _ORDINAL.search(message)
            if ordinal is not None:
                index = ordinal_index(ordinal.group(1))
                prior_candidates = self.references.candidate_product_ids
                if (
                    self.references.candidates_truncated
                    or index is None
                    or index >= len(prior_candidates)
                ):
                    self._ambiguous = kind
                    return None
                return UiEntity(kind="product", id=prior_candidates[index])
            if self.workflow is not None:
                targets = tuple(
                    s.target
                    for s in self.workflow.steps
                    if s.target and s.target.kind == kind and s.status != "cancelled"
                )
                if len({e.id for e in targets}) == 1:
                    return targets[0]
            id_ = (
                self.references.selected_product_id
                if re.search(r"之前选|原来选|原先选", self.message)
                else self.references.focused_product_id or self.references.selected_product_id
            )
            if (
                id_ is None
                and len(self.references.product_ids) == 1
                and not self.references.products_truncated
            ):
                id_ = self.references.product_ids[0]
            if id_ is not None:
                return UiEntity(kind="product", id=id_)
        if self.workflow is not None:
            targets = tuple(
                s.target
                for s in self.workflow.steps
                if s.target and s.target.kind == kind and s.status != "cancelled"
            )
            if len({e.id for e in targets}) == 1:
                return targets[0]
        return None

    def prepare(
        self, request: ToolCallRequest, *, preserve_product_targets: bool = False
    ) -> ToolCallRequest:
        arguments = to_mutable_json_object(request.arguments)
        if self.dispatch is not None and request.name in {
            BATCH_TOOL, "propose_order_dispatch", "list_managed_orders", "get_managed_order",
            "get_order", "get_order_status", "get_aftersales_context", "list_customer_orders",
        }:
            if request.name == BATCH_TOOL and request.name not in self.mutations:
                raise ValueError("当前没有准备发货提案的授权。")
            return self.dispatch.prepare(request)
        # Semantic plans can describe additional read goals using literal current
        # user evidence. They cannot enable a mutation or trust a client label.
        metadata = arguments.pop("interaction", None)
        if metadata is not None:
            # Advisory metadata cannot authorize or veto the call. Actual user
            # authority, operation and object checks still run below.
            if self.semantic_read_authority:
                self.confirm_read_intent(self._read_intent, goals=metadata)
            else:
                with suppress(ValueError):
                    self._semantic_goals(metadata)
        read_goal = self._read_goal(request)
        if request.name in _MUTATIONS and request.name not in self.mutations:
            raise ValueError("本轮没有要求这项操作，或原任务已有业务结果、前置条件尚未核实。")
        if (
            request.name == "propose_catalog_change"
            and arguments.get("operation") not in self.catalog_operations
        ):
            raise ValueError("请只准备用户明确要求的商品操作，不执行已被否定的上架或发布。")
        if request.name == "compare_products":
            message = (self._read_goal_evidence[self._steps.index(read_goal)][1]
                       if read_goal is not None else self.message)
            explicit = _entity_ids("product", message)
            selected = (
                tuple(e for e in self.ui_context.selection if e.kind == "product")
                if self.ui_context
                else ()
            )
            if 2 <= len(explicit) <= 4:
                arguments["product_ids"] = list(explicit)
            elif (self._recent_recommendation_pair is not None
                    and _RECENT_RECOMMENDATION_PAIR.fullmatch(self.message)):
                if len(self._recent_recommendation_pair) != 2:
                    raise ValueError("没有完整可核对的刚才推荐两款，请先明确选择比较商品。")
                arguments["product_ids"] = [str(id_) for id_ in self._recent_recommendation_pair]
            elif len(selected) == 2 and re.search(
                r"这两|两件|两款|选中|these|both", message, re.I
            ):
                arguments["product_ids"] = [str(e.id) for e in selected]
            elif self._read_product_ordinals:
                context = self.ui_context
                candidates = tuple(e.id for e in context.candidates if e.kind == "product") \
                    if context is not None else ()
                ids = candidates or self.references.candidate_product_ids
                positions = sorted(
                    [*_PRODUCT_ORDINAL.finditer(message),
                     *_RELATIVE_PRODUCT_ORDINAL.finditer(message)], key=lambda m: m.start(),
                )
                if positions:
                    truncated = (bool(context and context.truncated and (
                        not context.candidates_prefix
                        or _RELATIVE_PRODUCT_ORDINAL.search(message)
                    )) if candidates else self.references.candidates_truncated)
                    indices = _comparison_ordinal_order(message, len(ids))
                    if (truncated or _product_list_scope(message) == "ambiguous"
                            or indices is None):
                        raise ValueError("比较序号需要完整且明确的已展示商品列表。")
                    arguments["product_ids"] = [str(ids[index]) for index in indices]
                elif len(ids) == 2 and re.search(r"这两|两款|两件|both", message, re.I):
                    truncated = (bool(context and context.truncated) if candidates
                                 else self.references.candidates_truncated)
                    if truncated:
                        raise ValueError("比较这两款需要完整的已展示列表。")
                    arguments["product_ids"] = [str(id_) for id_ in ids]
        kind: EntityKind | None = None
        key: str | None = None
        if request.name in {
            "get_product_detail",
            "get_managed_product",
            "propose_cart_change",
            "propose_catalog_change",
            "propose_image_task",
            "portfolio_buy_now",
        }:
            kind, key = "product", "product_id"
        elif request.name in {
            "get_order",
            "get_order_status",
            "get_managed_order",
            "get_aftersales_context",
            "prepare_aftersales_request",
            "propose_order_dispatch",
        }:
            kind, key = "order", "order_id"
        elif request.name == "get_managed_refund":
            kind, key = "refund", "refund_id"
        # Recommendation revisions may read retained products and replacement
        # candidates. The replacement ordinal is not a detail-read selection.
        # Only the runtime can enable this for shopping consultation; mutation
        # authority above and executor resource access still apply unchanged.
        if (
            kind
            and key
            and not (
                preserve_product_targets
                and request.name == "get_product_detail"
                and isinstance(arguments.get("product_id"), str)
            )
        ):
            supports_order_no = request.name in {
                "get_order",
                "get_order_status",
                "get_managed_order",
                "get_aftersales_context",
                "get_managed_refund",
            }
            order_no = arguments.get("order_no")
            if (
                supports_order_no
                and isinstance(order_no, str)
                and re.search(
                    r"(?<![A-Za-z0-9_-])" + re.escape(order_no) + r"(?![A-Za-z0-9_-])",
                    self.message,
                )
            ):
                if key == "refund_id":
                    arguments[key] = None
                else:
                    arguments.pop(key, None)
                return request.model_copy(update={"arguments": to_json_object(arguments)})
            explicit_order = re.search(
                r"(?:订单(?:号)?|order)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9_-]{2,79})",
                self.message,
                re.I,
            )
            if (
                supports_order_no
                and explicit_order is not None
                and not _UUID.fullmatch(explicit_order.group(1))
            ):
                if key == "refund_id":
                    arguments[key] = None
                else:
                    arguments.pop(key, None)
                arguments["order_no"] = explicit_order.group(1)
                return request.model_copy(update={"arguments": to_json_object(arguments)})
            if (
                key == "order_id"
                and not supports_order_no
                and explicit_order is not None
                and not _UUID.fullmatch(explicit_order.group(1))
            ):
                expected_number = explicit_order.group(1)
                resolved: list[str] = []
                for observation in self._observations:
                    if (
                        not isinstance(observation, ToolSuccess)
                        or observation.tool_name
                        not in {
                            "get_order",
                            "get_order_status",
                            "get_managed_order",
                            "get_aftersales_context",
                            "list_managed_orders",
                        }
                        or not isinstance(observation.output, Mapping)
                    ):
                        continue
                    items = observation.output.get("items")
                    rows = items if isinstance(items, (tuple, list)) else (observation.output,)
                    for row in rows:
                        if (
                            isinstance(row, Mapping)
                            and row.get("order_no") == expected_number
                            and isinstance(row.get("order_id"), str)
                        ):
                            resolved.append(str(row["order_id"]))
                if len(set(resolved)) != 1:
                    raise ValueError("请先核对用户指定订单号的当前订单，再准备该订单的提案。")
                arguments["order_id"] = resolved[0]
                arguments.pop("order_no", None)
                return request.model_copy(update={"arguments": to_json_object(arguments)})
            if request.name in {"get_order", "get_order_status"}:
                scoped_orders = {
                    s.target.id
                    for s in self._steps
                    if request.name in _KINDS[s.kind][1]
                    and s.target is not None
                    and s.target.kind == "order"
                }
                if len(scoped_orders) > 1:
                    numbers = {
                        str(observation.output["order_no"])
                        for observation in self._observations
                        if isinstance(observation, ToolSuccess)
                        and observation.tool_name
                        in {"get_aftersales_context", "get_order", "list_customer_orders"}
                        and isinstance(observation.output, Mapping)
                        and isinstance(observation.output.get("order_no"), str)
                        and any(
                            str(observation.output.get("order_id")) == str(order_id)
                            for order_id in scoped_orders
                        )
                    }
                    if arguments.get("order_no") not in numbers:
                        raise ValueError("请先按所选订单ID核对订单号，再查询对应物流。")
                    arguments.pop("order_id", None)
                    return request.model_copy(update={"arguments": to_json_object(arguments)})
                selected_order = self.target("order")
                if selected_order is not None:
                    resolved_number = None
                    for observation in self._observations:
                        if not isinstance(observation, ToolSuccess) or not isinstance(
                            observation.output, Mapping
                        ):
                            continue
                        items = observation.output.get("items")
                        rows = items if isinstance(items, (list, tuple)) else (observation.output,)
                        for row in rows:
                            if (
                                isinstance(row, Mapping)
                                and str(row.get("order_id")) == str(selected_order.id)
                                and isinstance(row.get("order_no"), str)
                            ):
                                resolved_number = row["order_no"]
                    if resolved_number is None:
                        raise ValueError(
                            "请先用 get_aftersales_context 按当前 order_id 核对订单号。"
                            "再查询该订单。"
                        )
                    arguments["order_no"] = str(resolved_number)
                arguments.pop("order_id", None)
                return request.model_copy(update={"arguments": to_json_object(arguments)})
            scoped_steps = tuple(
                s
                for s in self._steps
                if request.name in _KINDS[s.kind][1]
                and s.target is not None
                and s.target.kind == kind
            )
            if read_goal is not None and read_goal.target is not None:
                scoped_steps = (read_goal,)
            scoped_targets = tuple(
                dict.fromkeys(s.target.id for s in scoped_steps if s.target is not None)
            )
            raw_id = arguments.get(key)
            target = None
            if len(scoped_targets) > 1:
                try:
                    current_id = UUID(str(raw_id))
                except ValueError:
                    current_id = None
                if current_id not in scoped_targets:
                    raise ValueError("请选择本任务中的明确对象，不猜测其它商品或订单。")
            else:
                target = (
                    UiEntity(kind=kind, id=scoped_targets[0])
                    if scoped_targets
                    else self.target(
                        kind, text=self._read_goal_evidence[self._steps.index(read_goal)][1]
                        if read_goal is not None else self.message,
                    )
                )
            if request.name in _MUTATIONS and self.workflow is not None:
                matching = tuple(
                    s for s in scoped_steps if s.target and str(s.target.id) == str(raw_id)
                )
                if (
                    matching
                    and not self._amendment
                    and all(
                        s.proposal is not None
                        or s.status in {"completed", "cancelled"}
                        or (s.operation == "purchase" and s.target and s.target.kind == "order")
                        for s in matching
                    )
                ):
                    raise ValueError("这项操作已有原业务结果或提案，请继续查看原记录。")
            if self._ambiguous == kind and request.name != "compare_products":
                raise ValueError("请选择明确的商品或订单，再继续这项操作。")
            if target is not None and (
                scoped_targets
                or self.workflow is not None
                or _DEICTIC.search(self.message)
                or _UUID.search(self.message)
                or key not in arguments
            ):
                arguments[key] = str(target.id)
                if key == "order_id":
                    arguments.pop("order_no", None)
                if key == "refund_id":
                    arguments["order_no"] = None
        if request.name == "propose_cart_change":
            product_id = str(arguments.get("product_id", ""))
            if (
                self.workflow is not None
                and any(
                    s.kind == "cart_change"
                    and s.id.endswith("-amendment")
                    and s.proposal is None
                    and s.status not in {"completed", "cancelled"}
                    and s.target is not None
                    and str(s.target.id) == product_id
                    for s in self.workflow.steps
                )
                and _QUANTITY_REQUEST.search(self.message) is None
            ):
                raise ValueError("上次数量修正尚未保存，请明确这次目标总数量；原提案没有被修改。")
            for source in (self.message, self.workflow_goal or ""):
                clauses = re.split(r"[，,。；;]", source)
                quantity_clauses = [
                    clause for clause in clauses if product_id and product_id in clause
                ]
                quantity_text = "，".join(quantity_clauses) if quantity_clauses else source
                quantity = _QUANTITY_REQUEST.search(quantity_text)
                if quantity is None:
                    continue
                raw = quantity.group(1) or quantity.group(2)
                numeric = ordinal_index(raw.replace("两", "二"))
                if not raw.isdecimal() and numeric is None:
                    raise ValueError("请明确要加入购物车的商品数量。")
                amount = int(raw) if raw.isdecimal() else (numeric or 0) + 1
                if re.search(r"再(?:加|加入|加购)|额外|多加", quantity_text):
                    cart = next(
                        (
                            r
                            for r in reversed(self._observations)
                            if isinstance(r, ToolSuccess)
                            and r.tool_name == "get_cart"
                            and isinstance(r.output, Mapping)
                        ),
                        None,
                    )
                    if cart is None or not isinstance(cart.output, Mapping):
                        raise ValueError("请先核对当前购物车，再计算追加后的总数量。")
                    items = cart.output.get("items")
                    existing = (
                        next(
                            (
                                item
                                for item in items
                                if isinstance(item, Mapping)
                                and str(item.get("product_id")) == product_id
                            ),
                            None,
                        )
                        if isinstance(items, (tuple, list))
                        else None
                    )
                    existing_quantity = existing.get("quantity") if existing is not None else None
                    if isinstance(existing_quantity, int):
                        amount += existing_quantity
                    elif cart.output.get("has_more") is not False:
                        raise ValueError("购物车列表尚未完整，请先找到该商品的当前数量。")
                arguments["quantity"] = amount
                break
        if request.name == "propose_catalog_change" and arguments.get("operation") != "create":
            if arguments.get("operation") in {"publish", "unpublish", "archive"}:
                arguments["content"] = None
            if "sku" in arguments:
                arguments["sku"] = None
            for observation in reversed(self._observations):
                if (
                    not isinstance(observation, ToolSuccess)
                    or observation.tool_name != "get_managed_product"
                    or not isinstance(observation.output, Mapping)
                ):
                    continue
                product = observation.output.get("product")
                if (
                    isinstance(product, Mapping)
                    and str(product.get("product_id")) == str(arguments.get("product_id"))
                    and type(product.get("version")) is int
                ):
                    arguments["expected_version"] = cast(int, product["version"])
                    break
        if read_goal is not None:
            self._read_call_goals[request.tool_call_id] = read_goal.id
        return request.model_copy(update={"arguments": to_json_object(arguments)})

    def _semantic_goals(self, value: object) -> None:
        if not isinstance(value, Mapping) or set(value) - {"goals"}:
            raise ValueError("Invalid interaction metadata")
        goals = value.get("goals", ())
        if not isinstance(goals, (list, tuple)) or len(goals) > 8:
            raise ValueError("Invalid interaction goals")
        validated: list[WorkflowKind] = []
        for goal in goals:
            if not isinstance(goal, Mapping) or set(goal) != {"kind", "evidence"}:
                raise ValueError("Invalid interaction goal")
            kind, evidence = goal.get("kind"), goal.get("evidence")
            if (
                not isinstance(kind, str)
                or kind not in _KINDS
                or not isinstance(evidence, str)
                or not evidence
                or len(evidence) > 160
                or evidence not in self.message
            ):
                raise ValueError("Interaction goal lacks current user evidence")
            if kind in _MUTATIONS.values() and not any(
                _MUTATIONS[n] == kind for n in self._requested_mutations
            ):
                raise ValueError("A semantic plan cannot authorize an operation")
            if kind == "refund_recovery" and not (
                re.search(dict(_PATTERNS)["refund_recovery"], self.message, re.I)
                or any(s.kind == "refund_recovery" for s in self._steps)
            ):
                raise ValueError("Refund lookup does not authorize recovery")
            if (
                kind not in _MUTATIONS.values()
                and _NEGATIVE.search(evidence)
                and not _READ_REQUEST.search(evidence)
            ):
                raise ValueError("A prohibited topic is not an additional read goal")
            validated.append(kind)
        for kind in validated:
            if not any(s.kind == kind for s in self._steps) and len(self._steps) < 12:
                title, _, entity_kind = _KINDS[kind]
                self._steps.append(
                    WorkflowStep(
                        id=f"step-{len(self._steps) + 1}",
                        kind=kind,
                        title=title,
                        target=self.target(entity_kind),
                    )
                )

    def plan(
        self,
        run_id: UUID,
        *,
        observations: tuple[ToolExecutionResult, ...] = (),
        answer: str | None = None,
        failed: bool = False,
    ) -> WorkflowPlan | None:
        if self.dispatch is not None:
            self.dispatch.workflow_id = self.workflow.id if self.workflow else run_id
            self._steps = self.dispatch.steps(self._steps, observations)
            frozen = tuple(self._steps)
            return WorkflowPlan(id=self.workflow.id if self.workflow else run_id,
                title=self.workflow.title if self.workflow else "准备订单发货",
                task_mode="merchant_ops", steps=frozen, status=workflow_status(frozen),
                clarification=self.dispatch.clarification(), dispatch_context=self.dispatch.context,
                summary="发货提案需要在界面中核对并明确确认；当前业务状态以服务器回执为准。")
        if not self._steps:
            return None
        steps: list[WorkflowStep] = []
        clarification: str | None = None
        needs_input = False
        if answer:
            try:
                parsed = json.loads(answer)
                needs_input = isinstance(parsed, dict) and parsed.get("outcome") == "needs_input"
                if needs_input and isinstance(parsed.get("content"), str):
                    clarification = parsed["content"][:300]
            except (ValueError, TypeError):
                pass
        for step in self._steps:
            results = [r for r in observations if r.tool_name in _KINDS[step.kind][1]]
            if self.semantic_read_authority:
                results = [r for r in results
                           if self._read_call_goals.get(r.tool_call_id) == step.id]
            if step.status == "cancelled":
                results = []
            if (
                self._amendment
                and self.workflow is not None
                and step.proposal is not None
                and any(s.id == step.id for s in self.workflow.steps)
            ):
                results = []
            siblings = tuple(s for s in self._steps if s.kind == step.kind)
            if len(siblings) > 1:
                results = [
                    r
                    for r in results
                    if (request := self._calls.get(r.tool_call_id)) is not None
                    and (
                        step.target is None
                        or str(step.target.id)
                        == str(
                            request.arguments.get(
                                "product_id",
                                request.arguments.get(
                                    "order_id", request.arguments.get("refund_id")
                                ),
                            )
                        )
                    )
                    and (
                        step.operation is None
                        or step.operation == request.arguments.get("operation")
                    )
                ]
            current = step
            if results:
                result = results[-1]
                request = self._calls.get(result.tool_call_id)
                if request is not None:
                    operation = request.arguments.get("operation")
                    if isinstance(operation, str) and operation in {
                        "create",
                        "update",
                        "publish",
                        "unpublish",
                        "archive",
                    }:
                        step = step.model_copy(update={"operation": operation})
                        current = step
                    entity_kind = _KINDS[step.kind][2]
                    key = (
                        "product_id"
                        if entity_kind == "product"
                        else "refund_id"
                        if entity_kind == "refund"
                        else "order_id"
                    )
                    target = request.arguments.get(key)
                    if entity_kind and isinstance(target, str):
                        try:
                            step = step.model_copy(
                                update={"target": UiEntity(kind=entity_kind, id=UUID(target))}
                            )
                            current = step
                        except ValueError:
                            pass
                if isinstance(result, ToolFailure):
                    current = step.model_copy(
                        update={
                            "status": "needs_input",
                            "detail": "未取得可确认的业务结果，请核对对象和所需信息后继续。",
                            "missing_fields": ("quantity",)
                            if step.kind == "cart_change" and step.id.endswith("-amendment")
                            else step.missing_fields,
                        }
                    )
                elif isinstance(result.output, Mapping):
                    output = result.output
                    if result.tool_name == "get_managed_refund":
                        step = step.model_copy(update={"operation": "managed_refund"})
                        current = step
                    elif result.tool_name == "get_managed_order":
                        order_id = output.get("order_id")
                        updates: dict[str, object] = {"operation": "managed_order"}
                        if isinstance(order_id, str):
                            with suppress(ValueError):
                                updates["target"] = UiEntity(kind="order", id=UUID(order_id))
                        step = step.model_copy(update=updates)
                        current = step
                    if step.kind.startswith("refund_"):
                        refund_id = output.get("refund_id")
                        order_id = output.get("order_id")
                        if not isinstance(refund_id, str) and isinstance(order_id, str):
                            with suppress(ValueError):
                                step = step.model_copy(
                                    update={"target": UiEntity(kind="order", id=UUID(order_id))}
                                )
                                current = step
                        if isinstance(refund_id, str):
                            try:
                                step = step.model_copy(
                                    update={"target": UiEntity(kind="refund", id=UUID(refund_id))}
                                )
                                current = step
                            except ValueError:
                                pass
                    proposal = output.get("proposal_id")
                    if (
                        isinstance(proposal, str)
                        and result.tool_name in _MUTATIONS
                        and result.tool_name != "portfolio_buy_now"
                    ):
                        try:
                            id_ = UUID(proposal)
                        except ValueError:
                            current = step.model_copy(update={"status": "failed"})
                        else:
                            proposal_kind = {
                                "cart_change": "cart",
                                "catalog_change": "catalog",
                                "dispatch": "dispatch",
                                "image_task": "image",
                                "aftersale_request": "aftersale",
                            }[step.kind]
                            status = (
                                "needs_confirmation"
                                if output.get("status") == "pending"
                                else "pending"
                            )
                            current = step.model_copy(
                                update={
                                    "status": status,
                                    "proposal": WorkflowProposal(
                                        kind=cast(
                                            Literal[
                                                "cart", "catalog", "dispatch", "image", "aftersale"
                                            ],
                                            proposal_kind,
                                        ),
                                        proposal_id=id_,
                                    ),
                                    "action": WorkflowAction(
                                        kind="proposal", target=proposal_kind, entity_id=id_
                                    ),
                                    "detail": "提案已保存，等待在原提案中核对和确认。",
                                }
                            )
                    elif step.kind == "refund_recovery":
                        done = (
                            output.get("state") == "succeeded"
                            or output.get("refund_state") == "succeeded"
                        )
                        current = step.model_copy(
                            update={
                                "status": "completed" if done else "needs_confirmation",
                                "detail": "原退款已确认成功。"
                                if done
                                else "已核查原退款，继续处理请进入原售后记录。",
                            }
                        )
                    elif step.kind in _MUTATIONS.values():
                        # The synthetic purchase adapter has a strict receipt;
                        # a mere accepted operation is insufficient.
                        done = (
                            result.tool_name == "portfolio_buy_now"
                            and output.get("status") == "paid"
                        )
                        current = step.model_copy(
                            update={"status": "completed" if done else "pending"}
                        )
                        order_id = output.get("order_id")
                        if result.tool_name == "portfolio_buy_now" and isinstance(order_id, str):
                            with suppress(ValueError):
                                current = current.model_copy(
                                    update={
                                        "operation": "purchase",
                                        "target": UiEntity(kind="order", id=UUID(order_id)),
                                        "status": "completed" if done else "running",
                                    }
                                )
                    elif (
                        output.get("status") in {"not_found", "forbidden", "error"}
                        or output.get("found") is False
                    ):
                        current = step.model_copy(
                            update={
                                "status": "needs_input",
                                "detail": "未找到当前可访问的业务记录，请重新选择。",
                            }
                        )
                    elif step.kind == "compare" and result.tool_name != "compare_products":
                        products = set()
                        for fact in results:
                            if not isinstance(fact, ToolSuccess) or not isinstance(
                                fact.output, Mapping
                            ):
                                continue
                            product = fact.output.get("product", fact.output)
                            if isinstance(product, Mapping) and isinstance(
                                product.get("product_id"), str
                            ):
                                products.add(str(product["product_id"]))
                        expected = (
                            tuple(
                                str(entity.id)
                                for entity in self.ui_context.selection
                                if entity.kind == "product"
                            )
                            if self.ui_context
                            else _entity_ids("product", self.message)
                        )
                        complete = len(products) >= 2 and (
                            not expected or set(expected) <= products
                        )
                        current = step.model_copy(
                            update={
                                "status": "completed" if complete else "needs_input",
                                "detail": "已核对各比较对象的当前事实。"
                                if complete
                                else "尚未核对全部比较对象，请补齐对象后继续。",
                            }
                        )
                    else:
                        current = step.model_copy(
                            update={"status": "completed", "detail": "已依据本次查询结果完成核对。"}
                        )
            elif step.status not in {"completed", "needs_confirmation", "cancelled"} and not (
                step.operation == "purchase"
                and step.target is not None
                and step.target.kind == "order"
            ):
                missing: tuple[str, ...] = ()
                if step.kind == "dispatch":
                    missing = ("carrier", "tracking_number")
                current = step.model_copy(
                    update={
                        "status": "failed"
                        if failed
                        else "needs_input"
                        if needs_input or missing
                        else "pending",
                        "missing_fields": missing,
                        "action": WorkflowAction(kind="resume", target="continue"),
                    }
                )
                if missing and clarification is None:
                    clarification = "请提供这笔订单的快递公司和运单号，再继续准备发货提案。"
            steps.append(current)
        choices: tuple[UiEntity, ...] = ()
        if self._ambiguous is not None:
            choices = (
                tuple(e for e in self.ui_context.candidates if e.kind == self._ambiguous)[:8]
                if self.ui_context
                else ()
            )
            if not choices and self._ambiguous == "product":
                choices = tuple(
                    UiEntity(kind="product", id=id_)
                    for id_ in self.references.candidate_product_ids
                )
            clarification = "请选择要处理的具体商品或订单。"
            steps = [
                s
                if s.status in {"completed", "needs_confirmation", "cancelled"}
                else s.model_copy(update={"status": "needs_input"})
                for s in steps
            ]
        frozen = tuple(steps)
        if self._overflow:
            clarification = (
                "一次最多处理12项操作。请先选定本批要处理的商品或任务，再开始执行。"
                "剩余目标保留在原需求中。"
            )
            frozen = tuple(
                s.model_copy(
                    update={"status": "needs_input", "detail": "本批尚未开始，请先缩小处理范围。"}
                )
                if s.status not in {"completed", "cancelled", "needs_confirmation"}
                else s
                for s in frozen
            )
        if self._conditional and not self.mutations and self._requested_mutations:
            clarification = "后续操作的前置条件尚未核实满足，请先核查原业务状态。"
            frozen = tuple(
                s.model_copy(update={"status": "needs_input"})
                if s.kind in _MUTATIONS.values()
                and s.status not in {"completed", "cancelled", "needs_confirmation"}
                else s
                for s in frozen
            )
        return WorkflowPlan(
            id=self.workflow.id if self.workflow else run_id,
            title=self.workflow.title
            if self.workflow
            else "、".join(s.title for s in frozen)[:160],
            status=workflow_status(frozen),
            task_mode=self.mode,
            steps=frozen,
            summary="已完成的项目保留；其余项目可以在原任务中继续。"
            if len(frozen) > 1
            else frozen[0].detail,
            clarification=clarification,
            choices=choices,
        )
