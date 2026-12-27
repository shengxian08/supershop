"""Owned merchant dispatch memory and bounded selections; UI labels grant no authority."""

# ruff: noqa: RUF001
import re
from collections.abc import Mapping
from contextlib import suppress
from uuid import UUID, uuid4

from ecommerce_agent.agent.models.interaction import (
    DispatchCandidate,
    DispatchContext,
    UiContext,
    UiEntity,
    WorkflowAction,
    WorkflowPlan,
    WorkflowProposal,
    WorkflowStep,
)
from ecommerce_agent.commerce.dispatch_proposals import (
    DispatchProposal,
    PreparedDispatchBatch,
    dispatch_batch_request_id,
)
from ecommerce_agent.presentation.task_models import TaskFact
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolExecutionResult,
    ToolSuccess,
    to_json_object,
)

BATCH_TOOL = "propose_order_dispatch_batch"


def resume_supplement(message: str, workflow: WorkflowPlan | None) -> str:
    """The frontend echo is context; only its explicit supplement is new user input."""
    if workflow is not None and message.startswith("继续处理原任务："):
        if "本次补充：" in message:
            return message.partition("本次补充：")[2].strip()
        return f"继续处理原任务：{workflow.title}"
    return message


def carrier_input(message: str) -> str | None:
    labelled = re.search(
        r"(?:承运商|快递公司|carrier)\s*(?:改为|改成|换成|设为|为|是|[:：])\s*"
        r"([^，,。；;\n]{1,100})",
        message,
        re.I,
    )
    if labelled:
        return re.split(r"(?:和|及)?运单|tracking_number", labelled[1], maxsplit=1)[0].strip()
    using = re.search(r"(?:使用|用)\s*([^，,。；;\n]{0,40}承运商)", message)
    return using[1].strip() if using else None


def order_number(message: str, context: DispatchContext) -> str | None:
    explicit = re.search(
        r"(?:订单(?:号)?|order)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9_-]{2,79})",
        message,
        re.I,
    )
    raw = explicit[1] if explicit else None
    if raw is None:
        matches = [
            candidate.order_no
            for candidate in context.candidates
            if re.search(
                r"(?<![A-Za-z0-9_-])" + re.escape(candidate.order_no) + r"(?![A-Za-z0-9_-])",
                message,
            )
        ]
        if len(matches) == 1:
            raw = matches[0]
        elif re.fullmatch(r"[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+[。.]?", message.strip()):
            raw = message.strip().rstrip("。.")
    if raw is not None:
        with suppress(ValueError):
            UUID(raw)
            return None
    return raw


def selection_positions(message: str) -> tuple[int, ...] | None:
    """Accept bounded ordinal/list/range replies, never numbers embedded in carrier data."""
    clause = re.search(
        r"(?:选择|选中|选|第)\s*([0-9一二三四五六七八九十]+"
        r"(?:\s*[-~～至到、,，]\s*(?:第)?[0-9一二三四五六七八九十]+)*)",
        message,
    )
    if clause is None:
        clause = re.match(
            r"^\s*([0-9一二三四五六七八九十]+"
            r"(?:\s*[-~～至到、,，]\s*[0-9一二三四五六七八九十]+)*)"
            r"\s*(?:笔|单|订单)?(?=[，,。；;\n]|$)",
            message,
        )
    raw = clause[1] if clause else message.strip().rstrip("。.")
    if not re.fullmatch(r"[0-9一二三四五六七八九十\s、,，\-~～至到]+", raw):
        return None

    def number(token: str) -> int:
        if token.isascii() and token.isdecimal():
            return int(token) if len(token) <= 3 else 1000
        digits = {char: index + 1 for index, char in enumerate("一二三四五六七八九")}
        if token in digits:
            return digits[token]
        if token == "十":
            return 10
        if token.startswith("十") and token[1:] in digits:
            return 10 + digits[token[1:]]
        return 20 if token == "二十" else 1000

    values: list[int] = []
    for part in re.split(r"[、,，]", raw):
        bounds = re.split(r"[-~～至到]", part.strip())
        if len(bounds) == 1:
            values.append(number(bounds[0]))
        elif len(bounds) == 2:
            first, last = (number(value.strip()) for value in bounds)
            if first > last or first < 1 or last > 20:
                return (1000,)
            values.extend(range(first, last + 1))
        else:
            return (1000,)
    return tuple(dict.fromkeys(values))


class DispatchDecision:
    def __init__(
        self,
        message: str,
        *,
        workflow: WorkflowPlan | None,
        goal: str | None,
        ui: UiContext | None,
        preparation_allowed: bool = False,
    ) -> None:
        self.message, self.workflow, self.ui = message, workflow, ui
        self.preparation_allowed = preparation_allowed
        self.workflow_id = workflow.id if workflow else None
        self.context = (workflow.dispatch_context if workflow else None) or DispatchContext(
            revision=1,
            carrier=carrier_input(goal or message),
            tracking_mode="synthetic_auto",
            candidate_snapshot_id=uuid4(),
        )
        mode_changed = self.context.tracking_mode != "synthetic_auto"
        # Only the runtime's trusted registry capability constructs this decision.
        self.context = self.context.model_copy(update={"tracking_mode": "synthetic_auto"})
        self.error: str | None = None
        self.operation = ui.dispatch_input.operation if ui and ui.dispatch_input else "prepare"
        self._seen: set[str] = set()
        self._requests: dict[str, ToolCallRequest] = {}
        self._number = order_number(message, self.context)
        self._number_resolved = False
        self._cancelled = bool(re.search(r"不要了|不需要了|取消.{0,8}任务|停止|先别继续", message))
        self._amended = False
        self._selection_explicit = False
        dispatch_input = ui.dispatch_input if ui else None
        if (
            dispatch_input
            and dispatch_input.candidate_snapshot_id is not None
            and dispatch_input.candidate_snapshot_id != self.context.candidate_snapshot_id
        ):
            self.error = "候选订单已刷新，请按当前展示的列表重新选择。"
        carrier = (
            dispatch_input.carrier
            if dispatch_input and dispatch_input.carrier
            else carrier_input(message)
        )
        if carrier is not None and carrier != self.context.carrier:
            self._amended = True
            self.context = self.context.model_copy(
                update={
                    "carrier": carrier,
                    "revision": self.context.revision
                    + (1 if workflow and workflow.dispatch_context else 0),
                }
            )
        elif re.search(r"重新准备", message) and workflow and workflow.dispatch_context:
            self._amended = True
            self.context = self.context.model_copy(update={"revision": self.context.revision + 1})
        positions = selection_positions(message)
        if self._number:
            self._selection_explicit = True
            self.context = self.context.model_copy(update={"selected_order_ids": ()})
        elif positions is not None:
            self._selection_explicit = True
            if len(positions) > 8:
                self.error = "一次最多选择8笔订单，请分批选择；本次未准备提案。"
            elif any(
                position < 1 or position > len(self.context.candidates) for position in positions
            ):
                self.error = "无法按原展示列表确定这些序号，请提供订单号或刷新候选后选择。"
            else:
                self.context = self.context.model_copy(
                    update={
                        "selected_order_ids": tuple(
                            self.context.candidates[position - 1].order_id for position in positions
                        )
                    }
                )
        elif (
            ui
            and not ui.selection
            and dispatch_input
            and dispatch_input.operation in {"refresh_candidates", "next_page"}
            and dispatch_input.candidate_snapshot_id == self.context.candidate_snapshot_id
        ):
            self._selection_explicit = True
            self.context = self.context.model_copy(update={"selected_order_ids": ()})
        elif ui and ui.selection:
            self._selection_explicit = True
            ids = tuple(entity.id for entity in ui.selection if entity.kind == "order")
            allowed = set(self.context.selected_order_ids) | {
                candidate.order_id for candidate in self.context.candidates
            }
            if (
                not dispatch_input
                or dispatch_input.candidate_snapshot_id is None
                or not ids
                or not set(ids) <= allowed
            ):
                self.error = "请刷新候选订单，并在当前任务的列表中重新选择。"
            elif self.error is None:
                self.context = self.context.model_copy(update={"selected_order_ids": ids})
        if self.error:
            self.context = self.context.model_copy(update={"selected_order_ids": ()})
        if mode_changed:
            # Resolve the current reply against its visible legacy snapshot first,
            # then bind the resulting snapshot to the trusted new mode.
            self.context = self.context.model_copy(update={"candidate_snapshot_id": uuid4()})

    @property
    def needs_candidates(self) -> bool:
        return (
            not self.context.candidates and not self.context.selected_order_ids and not self._number
        )

    @property
    def can_prepare(self) -> bool:
        return bool(
            self.preparation_allowed
            and self.operation == "prepare"
            and self.context.selected_order_ids
            and self.context.carrier
            and not self.error
            and not self._cancelled
        )

    def record_request(self, request: ToolCallRequest) -> None:
        self._requests[request.tool_call_id] = request

    def observe(self, observations: tuple[ToolExecutionResult, ...]) -> None:
        for result in observations:
            if result.tool_call_id in self._seen:
                continue
            request = self._requests.get(result.tool_call_id)
            if (
                request is None
                or not isinstance(result, ToolSuccess)
                or not isinstance(result.output, Mapping)
            ):
                continue
            self._seen.add(result.tool_call_id)
            if (
                result.tool_name == "list_managed_orders"
                and request.arguments.get("dispatchable_only") is True
            ):
                rows = result.output.get("items")
                if not isinstance(rows, (list, tuple)) or len(rows) > 20:
                    self.error = "候选订单查询结果不完整，请刷新后重试。"
                    continue
                candidates: list[DispatchCandidate] = []
                try:
                    for index, row in enumerate(rows):
                        if not isinstance(row, Mapping) or row.get("status") != "paid":
                            raise ValueError
                        candidates.append(
                            DispatchCandidate(
                                order_id=UUID(str(row.get("order_id"))),
                                order_no=str(row.get("order_no") or ""),
                                ordinal=index + 1,
                            )
                        )
                    self.context = DispatchContext.model_validate(
                        {
                            **self.context.model_dump(),
                            "candidate_snapshot_id": uuid4(),
                            "candidates": tuple(candidates),
                            "has_more": result.output.get("has_more", False),
                            "next_cursor": result.output.get("next_cursor"),
                        }
                    )
                except (ValueError, TypeError):
                    self.error = "候选订单查询结果不完整，请刷新后重试。"
            elif result.tool_name == "get_managed_order" and self._number:
                if result.output.get("order_no") != self._number:
                    self.error = "尚未核对所指定订单号，请确认订单号后重试。"
                    continue
                try:
                    order_id = UUID(str(result.output.get("order_id")))
                except ValueError:
                    continue
                self._number_resolved = True
                self.context = self.context.model_copy(update={"selected_order_ids": (order_id,)})

    def prepare(self, request: ToolCallRequest) -> ToolCallRequest:
        if request.name == BATCH_TOOL:
            if not self.can_prepare:
                raise ValueError(
                    self.error or "请先选择具体订单并提供承运商；模拟运单由服务器自动生成。"
                )
            return request.model_copy(
                update={
                    "arguments": to_json_object(
                        {
                            "order_ids": [
                                str(order_id) for order_id in self.context.selected_order_ids
                            ],
                            "carrier": self.context.carrier,
                            "revision": self.context.revision,
                        }
                    )
                }
            )
        if request.name == "propose_order_dispatch":
            raise ValueError("当前模拟发货使用批量准备工具，运单由服务器按订单自动生成。")
        if request.name in {
            "get_order",
            "get_order_status",
            "get_aftersales_context",
            "list_customer_orders",
        }:
            raise ValueError("本任务是商家发货，请保留原任务并使用商家订单工具。")
        if request.name == "list_managed_orders":
            if self._number or (self.context.candidates and self.operation == "prepare"):
                raise ValueError("已展示的订单序号保持原顺序；请直接准备选中订单，或明确刷新候选。")
            if self.error:
                raise ValueError(self.error)
            cursor = self.context.next_cursor if self.operation == "next_page" else None
            if self.operation == "next_page" and (not self.context.has_more or cursor is None):
                raise ValueError("当前候选已是最后一页。")
            return request.model_copy(
                update={
                    "arguments": to_json_object(
                        {
                            "cursor": cursor,
                            "dispatchable_only": True,
                        }
                    )
                }
            )
        if request.name == "get_managed_order":
            if self._number and not self._number_resolved:
                return request.model_copy(
                    update={"arguments": to_json_object({"order_no": self._number})}
                )
            raise ValueError("当前发货所选订单由准备工具核对，不需要重复读取地址或订单详情。")
        return request

    def steps(
        self, previous: list[WorkflowStep], observations: tuple[ToolExecutionResult, ...] = ()
    ) -> list[WorkflowStep]:
        self.observe(observations)
        retained = [step for step in previous if step.kind != "dispatch"]
        originals = [step for step in previous if step.kind == "dispatch"]
        selected = self.context.selected_order_ids
        if len(retained) + len(selected) > 12:
            self.error = "原任务与发货步骤一次最多处理12项，请减少本批订单后继续。"
            self.context = self.context.model_copy(update={"selected_order_ids": ()})
            selected = ()
        if not selected:
            placeholder = next((step for step in originals if step.target is None), None)
            retained.append(
                (
                    placeholder
                    or WorkflowStep(id="dispatch", kind="dispatch", title="准备订单发货")
                ).model_copy(
                    update={
                        "status": "cancelled" if self._cancelled else "needs_input",
                        "proposal": None,
                        "missing_fields": ("order",),
                        "action": WorkflowAction(kind="resume", target="continue"),
                    }
                )
            )
            return retained
        for order_id in selected:
            original = next(
                (step for step in originals if step.target and step.target.id == order_id), None
            )
            if original is None:
                original = WorkflowStep(
                    id="dispatch-" + order_id.hex,
                    kind="dispatch",
                    title="准备订单发货",
                    target=UiEntity(kind="order", id=order_id),
                )
            old_proposals = (
                {step.proposal.proposal_id for step in self.workflow.steps if step.proposal}
                if self.workflow
                else set()
            )
            if (
                self._amended
                and original.status != "completed"
                and (original.proposal is None or original.proposal.proposal_id in old_proposals)
            ):
                original = original.model_copy(
                    update={"proposal": None, "status": "pending", "action": None}
                )
            current = original
            for result in observations:
                if (
                    result.tool_name != BATCH_TOOL
                    or not isinstance(result, ToolSuccess)
                    or not isinstance(result.output, Mapping)
                ):
                    continue
                request = self._requests.get(result.tool_call_id)
                requested_ids = request.arguments.get("order_ids") if request else None
                if (
                    request is None
                    or not isinstance(requested_ids, (tuple, list))
                    or str(order_id) not in requested_ids
                ):
                    continue
                items = result.output.get("items")
                if not isinstance(items, (list, tuple)) or tuple(
                    str(item.get("order_id")) for item in items if isinstance(item, Mapping)
                ) != tuple(requested_ids):
                    continue
                matching = [
                    item
                    for item in items
                    if isinstance(item, Mapping) and item.get("order_id") == str(order_id)
                ]
                if len(matching) != 1:
                    continue
                item = matching[0]
                try:
                    proposal = DispatchProposal.model_validate(item.get("proposal"))
                    if (
                        item.get("status") != "prepared"
                        or proposal.input.order_id != order_id
                        or proposal.order.order_id != order_id
                        or proposal.input.carrier != self.context.carrier
                        or proposal.status not in {"pending", "applied"}
                        or self.workflow_id is None
                        or proposal.client_request_id
                        != dispatch_batch_request_id(
                            self.workflow_id, order_id, self.context.revision
                        )
                    ):
                        raise ValueError
                    proposal_id = proposal.proposal_id
                    if proposal.input.tracking_number != "SYNTH-" + proposal_id.hex.upper():
                        raise ValueError
                    if proposal.status == "applied" and not self.applied_proof(proposal):
                        raise ValueError
                except (ValueError, TypeError):
                    current = original.model_copy(
                        update={
                            "status": "needs_input",
                            "detail": "这笔订单尚未取得可核对的发货提案，请核对当前状态后继续。",
                        }
                    )
                    continue
                current = original.model_copy(
                    update={
                        "status": "completed"
                        if proposal.status == "applied"
                        else "needs_confirmation",
                        "proposal": WorkflowProposal(kind="dispatch", proposal_id=proposal_id),
                        "missing_fields": (),
                        "action": WorkflowAction(
                            kind="proposal", target="dispatch", entity_id=proposal_id
                        ),
                        "detail": "订单发货已有服务器确认回执。"
                        if proposal.status == "applied"
                        else "发货提案已准备，模拟运单已由服务器生成；请核对后在界面中明确确认。",
                    }
                )
            if current.proposal is None:
                current = current.model_copy(
                    update={
                        "status": "cancelled" if self._cancelled else "needs_input",
                        "missing_fields": () if self.context.carrier else ("carrier",),
                        "action": WorkflowAction(kind="resume", target="continue"),
                    }
                )
            retained.append(current)
        return retained

    @staticmethod
    def applied_proof(proposal: DispatchProposal) -> bool:
        result = proposal.result
        return bool(
            proposal.finished_at is not None
            and result is not None
            and result.order_id == proposal.input.order_id
            and result.shipment is not None
            and result.shipment.carrier == proposal.input.carrier
            and result.shipment.tracking_number == proposal.input.tracking_number
            and any(event.operation == "dispatch" for event in result.events)
        )

    def facts(
        self, steps: tuple[WorkflowStep, ...], observations: tuple[ToolExecutionResult, ...]
    ) -> tuple[TaskFact, ...]:
        verified = {
            step.proposal.proposal_id for step in steps if step.kind == "dispatch" and step.proposal
        }
        facts: list[TaskFact] = []
        for result in observations:
            if (
                not isinstance(result, ToolSuccess)
                or result.tool_name != BATCH_TOOL
                or result.tool_call_id not in self._requests
            ):
                continue
            try:
                batch = PreparedDispatchBatch.model_validate(result.output)
            except ValueError:
                continue
            for index, item in enumerate(batch.items):
                proposal = item.proposal
                if proposal is None or proposal.proposal_id not in verified:
                    continue
                for path, label, value in (
                    ("order.order_no", "订单号", proposal.order.order_no),
                    ("input.carrier", "承运商", proposal.input.carrier),
                    ("input.tracking_number", "运单号", proposal.input.tracking_number),
                    ("status", "提案状态", proposal.status),
                ):
                    facts.append(
                        TaskFact(
                            tool_call_id=result.tool_call_id,
                            tool_name=BATCH_TOOL,
                            path=f"items.{index}.proposal.{path}",
                            label=label,
                            value=value,
                            display_value="待确认" if value == "pending" else value,
                            subject=proposal.order.order_no,
                        )
                    )
        return tuple(facts[-40:])

    def clarification(self) -> str | None:
        if self.error:
            return self.error
        if self._cancelled:
            return None
        if not self.preparation_allowed:
            return "本次未准备发货提案，原任务的订单选择和承运商信息已保留。"
        if not self.context.selected_order_ids:
            return (
                "请提供要发货的订单号。"
                if self._number or not self.context.candidates
                else "请选择本次要准备发货的订单（最多8笔），可回复序号、序号列表、范围或订单号。"
            )
        if not self.context.carrier:
            return "请提供本批订单使用的承运商；模拟运单将由服务器自动生成。"
        return None
