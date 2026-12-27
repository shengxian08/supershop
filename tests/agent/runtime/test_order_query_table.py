"""Read-only order answers preserve semantic scope and business evidence."""

import json
from collections.abc import Mapping

import pytest
from pydantic import BaseModel

from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelToolCall
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess
from ecommerce_agent.agent.runtime.dialogue import DialogueDecision
from ecommerce_agent.agent.runtime.task_results import verify_task_answer
from ecommerce_agent.presentation.models import CustomerOrdersBlock
from ecommerce_agent.presentation.order_queries import scope_order_query_presentation
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    ToolError,
    ToolFailure,
    ToolSuccess,
    to_json_object,
)
from tests.agent.runtime.test_runtime import RUN_ID, TOOL_CONTEXT, runtime
from tests.fakes.tools import StubTool

STAMP = "2026-10-24T08:00:00+00:00"
MESSAGE = "查询我耳机的订单和物流到哪里了"
ORDER_ROWS: list[dict[str, object]] = [
    {
        "order_id": f"00000000-0000-0000-0000-0000000000{index}",
        "order_no": number,
        "status": "paid",
        "currency": "CNY",
        "total_amount_minor": amount,
        "created_at": STAMP,
        "item_names": [name],
    }
    for index, number, name, amount in (
        (11, "TEST-CUP", "旅行杯", 9900),
        (12, "TEST-HEADPHONE-A", "通勤耳机", 19900),
        (13, "TEST-HEADPHONE-B", "运动耳机", 29900),
    )
]


def orders() -> ToolSuccess:
    return ToolSuccess(
        tool_call_id="own-orders",
        tool_name="list_customer_orders",
        output=to_json_object(
            {"items": ORDER_ROWS, "has_more": False, "next_cursor": None, "observed_at": STAMP}
        ),
    )


def status(number: str, shipment: object = None) -> ToolSuccess:
    return ToolSuccess(
        tool_call_id=number,
        tool_name="get_order_status",
        output=to_json_object({"order_no": number, "status": "paid", "shipment": shipment}),
    )


def answer(*indices: int, outcome: str = "answer") -> str:
    return json.dumps(
        {
            "outcome": outcome,
            "content": "已送达且退款到账",
            "facts": [
                {"tool_call_id": "own-orders", "path": f"items.{index}.status", "value": "paid"}
                for index in indices
            ],
        },
        ensure_ascii=False,
    )


def test_order_lookup_table_uses_only_semantically_selected_verified_rows() -> None:
    text, task = verify_task_answer(
        "aftersales", answer(1, 2, 1), (orders(),), intent="order_lookup", user_message=MESSAGE
    )
    assert "| 订单号 | 商品 | 金额 | 订单状态 | 物流进度 | 下单时间 |" in text
    assert "TEST-CUP" not in text and "旅行杯" not in text
    assert text.count("TEST-HEADPHONE-A") == text.count("TEST-HEADPHONE-B") == 1
    assert "199.00" in text and "299.00" in text and "尚未查询" in text
    assert "哪一笔订单" not in text and "退款到账" not in text
    assert task.data.outcome == "verified" and not task.data.clarification_fields
    assert [(fact.tool_call_id, fact.path) for fact in task.data.facts][:2] == [
        ("own-orders", "items.1.status"),
        ("own-orders", "items.2.status"),
    ]


def test_tracking_table_uses_actual_shipment_without_inferring_transport_from_payment() -> None:
    shipment = {
        "carrier": "测试物流",
        "tracking_number": "SYNTHETIC-123",
        "status": "in_transit",
        "latest_event": {"description": "已到转运中心", "location": "杭州", "occurred_at": STAMP},
        "estimated_delivery_at": None,
    }
    text, _ = verify_task_answer(
        "aftersales",
        answer(1, 2),
        (orders(), status("TEST-HEADPHONE-A", shipment), status("TEST-HEADPHONE-B")),
        intent="tracking",
    )
    assert "| 订单号 |" in text and "TEST-CUP" not in text
    assert "杭州" in text and "已到转运中心" in text and "SYNTHETIC-123" in text
    assert "待发货" in text and "已送达" not in text and "退款到账" not in text


def test_tracking_failure_is_not_reported_as_unqueried_or_success() -> None:
    failed = ToolFailure(
        tool_call_id="failed-logistics",
        tool_name="get_order_status",
        error=ToolError(code="TOOL_TIMEOUT", message="synthetic timeout"),
    )
    text, task = verify_task_answer("aftersales", answer(1), (orders(), failed), intent="tracking")
    assert "查询失败" in text and "尚未查询" not in text
    assert "已查询当前订单与物流信息" not in text
    assert task.data.issues


def test_denied_exact_order_does_not_claim_a_result_or_fall_back_to_another_order() -> None:
    denied = ToolFailure(
        tool_call_id="denied",
        tool_name="get_aftersales_context",
        error=ToolError(code="forbidden", message="synthetic ownership rejection"),
    )
    text, task = verify_task_answer(
        "aftersales",
        json.dumps({"outcome": "unknown", "content": "换一笔", "facts": []}),
        (denied,),
        intent="order_lookup",
    )
    assert "查询失败" in text and "本人订单号" in text and "| 订单号 |" not in text
    assert task.data.outcome == "needs_input" and not task.data.facts


def test_refund_state_comes_only_from_the_selected_orders_own_aftersale_context() -> None:
    own_context = ToolSuccess(
        tool_call_id="own-context",
        tool_name="get_aftersales_context",
        output=to_json_object({"order_no": "TEST-HEADPHONE-A", "status": "paid", "cases": []}),
    )
    other_context = ToolSuccess(
        tool_call_id="other-context",
        tool_name="get_aftersales_context",
        output=to_json_object(
            {
                "order_no": "TEST-CUP",
                "status": "refunded",
                "cases": [{"status": "refunded"}],
            }
        ),
    )
    text, _ = verify_task_answer(
        "aftersales", answer(1), (orders(), own_context, other_context), intent="order_lookup"
    )
    assert "未查到已提交的售后申请" in text and "不能代替退款进度" in text
    assert "已退款" not in text and "TEST-CUP" not in text


def test_unread_order_pages_are_disclosed_instead_of_claiming_all_matches() -> None:
    page = orders().model_copy(
        update={
            "output": to_json_object(
                {
                    "items": ORDER_ROWS,
                    "has_more": True,
                    "next_cursor": str(ORDER_ROWS[-1]["order_id"]),
                    "observed_at": STAMP,
                }
            )
        }
    )
    text, _ = verify_task_answer("aftersales", answer(1), (page,), intent="tracking")
    assert "后续订单尚未查询" in text


def test_order_table_escapes_product_data_without_creating_extra_markdown_rows() -> None:
    row = {**ORDER_ROWS[1], "item_names": ["耳机|赠品\n[链接](https://example.test)"]}
    source = orders().model_copy(
        update={
            "output": to_json_object(
                {
                    "items": [row],
                    "has_more": False,
                    "next_cursor": None,
                    "observed_at": STAMP,
                }
            )
        }
    )
    text, _ = verify_task_answer("aftersales", answer(0), (source,), intent="order_lookup")
    assert "耳机\\|赠品" in text and "\\[链接\\]" in text
    assert len([line for line in text.splitlines() if line.startswith("| ")]) == 3


def test_unresolved_order_scope_keeps_clarification_and_never_makes_empty_result_table() -> None:
    text, task = verify_task_answer(
        "aftersales",
        json.dumps({"outcome": "needs_input", "content": "请提供订单", "facts": []}),
        (orders(),),
        intent="tracking",
    )
    assert task.data.outcome == "needs_input" and task.data.clarification_fields == ("order",)
    assert "哪一笔订单" in text and "| 订单号 |" not in text


def test_explicit_semantic_order_clarification_survives_candidate_facts() -> None:
    envelope = json.loads(answer(1, 2, outcome="needs_input"))
    envelope["clarification_fields"] = ["order"]
    text, task = verify_task_answer(
        "aftersales", json.dumps(envelope), (orders(),), intent="tracking"
    )
    assert task.data.outcome == "needs_input" and task.data.clarification_fields == ("order",)
    assert "哪一笔订单" in text


@pytest.mark.parametrize("selected_index", [0, 1])
@pytest.mark.parametrize("across_pages", [False, True])
def test_conflicting_order_ids_cannot_enter_scope_through_a_shared_public_number(
    selected_index: int,
    across_pages: bool,
) -> None:
    conflicting = [{**row, "order_no": "TEST-SHARED-NUMBER"} for row in ORDER_ROWS[1:]]
    pages = [[ORDER_ROWS[0], row] for row in conflicting] if across_pages else [conflicting]
    observed = tuple(
        ToolSuccess(
            tool_call_id=f"collision-page-{page_index}",
            tool_name="list_customer_orders",
            output=to_json_object(
                {
                    "items": rows,
                    "has_more": page_index < len(pages) - 1,
                    "next_cursor": None,
                    "observed_at": STAMP,
                }
            ),
        )
        for page_index, rows in enumerate(pages)
    )
    call_id = f"collision-page-{selected_index}" if across_pages else "collision-page-0"
    path = "items.1.status" if across_pages else f"items.{selected_index}.status"
    text, task = verify_task_answer(
        "aftersales",
        json.dumps(
            {
                "outcome": "answer",
                "content": "只展示已核对的目标订单",
                "facts": [
                    {
                        "tool_call_id": call_id,
                        "path": path,
                        "value": "paid",
                    }
                ],
            }
        ),
        observed,
        intent="order_lookup",
    )
    selected = conflicting[selected_index]
    assert ("通勤耳机", "运动耳机")[selected_index] in text
    assert ("通勤耳机", "运动耳机")[1 - selected_index] not in text
    assert [(fact.tool_call_id, fact.path) for fact in task.data.facts] == [(call_id, path)]
    projected = scope_order_query_presentation(project_results(observed), task, observed)
    assert projected is not None
    assert [
        str(row.order_id)
        for block in projected.blocks
        if isinstance(block, CustomerOrdersBlock)
        for row in block.data.items
    ] == [
        selected["order_id"],
    ]


@pytest.mark.parametrize("tool", ["get_order", "get_order_status", "get_aftersales_context"])
def test_readonly_queries_may_read_each_known_owned_candidate(tool: str) -> None:
    decision = DialogueDecision(MESSAGE, "aftersales", SessionReferences())
    decision.validate_metadata({"intent": "tracking", "evidence": {"intent": MESSAGE}})
    for index in (1, 2):
        request = ToolCallRequest(
            tool_call_id=f"read-{index}",
            name=tool,
            arguments={"order_no": str(ORDER_ROWS[index]["order_no"])},
        )
        assert not decision.needs_order_selection(request, (orders(),))
    unknown = ToolCallRequest(tool_call_id="unknown", name=tool, arguments={"order_no": "UNKNOWN"})
    assert decision.needs_order_selection(unknown, (orders(),))


def test_aftersale_target_selection_guard_still_applies() -> None:
    decision = DialogueDecision("帮我申请售后", "aftersales", SessionReferences())
    request = ToolCallRequest(
        tool_call_id="context", name="get_aftersales_context", arguments={"order_no": "TEST-CUP"}
    )
    assert decision.needs_order_selection(request, (orders(),))


def test_current_semantic_read_intent_refines_legacy_order_keyword_guess() -> None:
    message = "查看我买的声音设备在路上哪一站"
    decision = DialogueDecision(message, "aftersales", SessionReferences())
    decision.validate_metadata({"intent": "tracking", "evidence": {"intent": message}})
    assert decision.intent == "tracking"


def test_current_read_scope_does_not_reuse_a_previous_aftersale_reason_target() -> None:
    decision = DialogueDecision(
        MESSAGE,
        "aftersales",
        SessionReferences(selected_order_no="TEST-CUP", pending_question="reason"),
    )
    request = ToolCallRequest(
        tool_call_id="status", name="get_order_status", arguments={"order_no": "TEST-HEADPHONE-A"}
    )
    assert decision.prepare(request).arguments["order_no"] == "TEST-HEADPHONE-A"


def test_missing_shipment_field_remains_unknown_even_after_status_tool_success() -> None:
    observed = ToolSuccess(
        tool_call_id="incomplete-status",
        tool_name="get_order_status",
        output=to_json_object({"order_no": "TEST-HEADPHONE-A", "status": "paid"}),
    )
    text, _ = verify_task_answer("aftersales", answer(1), (orders(), observed), intent="tracking")
    assert "待发货" not in text and "尚未取得" in text


def test_non_string_final_intent_cannot_break_read_answer_handling() -> None:
    decision = DialogueDecision(MESSAGE, "aftersales", SessionReferences())
    decision.accept_answer_intent({"unexpected": "tracking"})
    assert decision.intent == "tracking"


def test_long_current_message_can_supply_final_semantic_read_intent() -> None:
    decision = DialogueDecision("查看" + "订单范围条件" * 60, "aftersales", SessionReferences())
    decision.accept_answer_intent("tracking")
    assert decision.intent == "tracking"


def test_read_gate_remembers_owned_matching_candidates_from_earlier_pages() -> None:
    decision = DialogueDecision(MESSAGE, "aftersales", SessionReferences())
    later_page = orders().model_copy(
        update={
            "output": to_json_object(
                {
                    "items": ORDER_ROWS[:1],
                    "has_more": False,
                    "next_cursor": None,
                    "observed_at": STAMP,
                }
            )
        }
    )
    request = ToolCallRequest(
        tool_call_id="earlier-candidate",
        name="get_order_status",
        arguments={"order_no": "TEST-HEADPHONE-A"},
    )
    assert not decision.needs_order_selection(request, (orders(), later_page))


def test_nested_order_fact_subject_is_public_order_number_and_keeps_original_path() -> None:
    detail = ToolSuccess(
        tool_call_id="detail",
        tool_name="get_order",
        output=to_json_object(
            {
                "order_no": "TEST-HEADPHONE-A",
                "status": "paid",
                "items": [{"name": "不应成为订单主体的商品名", "quantity": 2}],
            }
        ),
    )
    text, task = verify_task_answer(
        "aftersales",
        json.dumps(
            {
                "outcome": "answer",
                "content": "详情",
                "facts": [
                    {
                        "tool_call_id": "detail",
                        "path": "items.0.quantity",
                        "value": 2,
                    }
                ],
            }
        ),
        (detail,),
        intent="order_lookup",
    )
    assert task.data.facts[0].subject == "TEST-HEADPHONE-A"
    assert task.data.facts[0].path == "items.0.quantity" and "| 订单号 |" in text


class QueryOutput(BaseModel):
    items: list[dict[str, object]] = ORDER_ROWS
    has_more: bool = False
    next_cursor: None = None
    observed_at: str = STAMP


class OwnOrders(StubTool):
    def __init__(self) -> None:
        super().__init__("list_customer_orders")

    @property
    def definition(self) -> ToolDefinition:
        return super().definition.model_copy(update={"read_only": True})

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        return QueryOutput()


class StatusOutput(BaseModel):
    order_no: str
    status: str = "paid"
    shipment: None = None


class OwnStatus(OwnOrders):
    def __init__(self) -> None:
        StubTool.__init__(self, "get_order_status")

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        return StatusOutput(order_no=str(arguments["order_no"]))


class PagedOrders(OwnOrders):
    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        self.calls.append((context, dict(arguments)))
        return QueryOutput(
            items=ORDER_ROWS[1:] if len(self.calls) == 1 else ORDER_ROWS[:1],
            has_more=len(self.calls) == 1,
            next_cursor=None,
        )


@pytest.mark.asyncio
async def test_matching_order_projection_retains_selected_rows_from_earlier_pages() -> None:
    own_orders = PagedOrders()
    final = json.loads(answer(0, 1))
    final["facts"] = [
        {"tool_call_id": "page-one", "path": f"items.{index}.status", "value": "paid"}
        for index in (0, 1)
    ]
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="page-one",
                    name="list_customer_orders",
                    arguments={},
                )
            ),
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="page-two",
                    name="list_customer_orders",
                    arguments={"cursor": "synthetic"},
                )
            ),
            ModelAnswer(content=json.dumps(final)),
        ]
    )
    result = await runtime(provider, own_orders).run(
        run_id=RUN_ID, user_message=MESSAGE, tool_context=TOOL_CONTEXT, task_mode="aftersales"
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    assert [
        row.order_no
        for block in result.presentation.blocks
        if isinstance(block, CustomerOrdersBlock)
        for row in block.data.items
    ] == [
        "TEST-HEADPHONE-A",
        "TEST-HEADPHONE-B",
    ]
    assert "TEST-CUP" not in result.answer


@pytest.mark.asyncio
async def test_runtime_reads_all_matching_known_orders_without_choose_one_gate() -> None:
    own_orders, own_status = OwnOrders(), OwnStatus()
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="own-orders",
                    name="list_customer_orders",
                    arguments={"dialogue": {"intent": "tracking", "evidence": {"intent": MESSAGE}}},
                )
            ),
            *[
                ModelToolCall(
                    request=ToolCallRequest(
                        tool_call_id=f"status-{index}",
                        name="get_order_status",
                        arguments={"order_no": number},
                    )
                )
                for index, number in enumerate(("TEST-HEADPHONE-A", "TEST-HEADPHONE-B"))
            ],
            ModelAnswer(content=answer(1, 2)),
        ]
    )
    result = await runtime(provider, own_orders, own_status).run(
        run_id=RUN_ID, user_message=MESSAGE, tool_context=TOOL_CONTEXT, task_mode="aftersales"
    )
    assert isinstance(result, AgentRunSuccess) and result.tool_calls == 3
    assert [arguments["order_no"] for _, arguments in own_status.calls] == [
        "TEST-HEADPHONE-A",
        "TEST-HEADPHONE-B",
    ]
    assert "哪一笔订单" not in result.answer and "待发货" in result.answer


@pytest.mark.asyncio
async def test_runtime_projects_only_verified_matching_orders_without_reindexing_facts() -> None:
    own_orders = OwnOrders()
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="own-orders",
                    name="list_customer_orders",
                    arguments={"dialogue": {"intent": "tracking", "evidence": {"intent": MESSAGE}}},
                )
            ),
            ModelAnswer(content=answer(1, 2)),
        ]
    )
    result = await runtime(provider, own_orders).run(
        run_id=RUN_ID, user_message=MESSAGE, tool_context=TOOL_CONTEXT, task_mode="aftersales"
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    projected = [
        block for block in result.presentation.blocks if isinstance(block, CustomerOrdersBlock)
    ]
    assert len(projected) == 1
    assert [row.order_no for row in projected[0].data.items] == [
        "TEST-HEADPHONE-A",
        "TEST-HEADPHONE-B",
    ]
    task = next(block for block in result.presentation.blocks if block.kind == "agent_task")
    assert [fact.path for fact in task.data.facts] == ["items.1.status", "items.2.status"]
    assert task.data.selected_order_no is None
    assert "TEST-CUP" not in result.answer and "哪一笔订单" not in result.answer


@pytest.mark.asyncio
async def test_final_semantic_read_intent_refines_legacy_guess_without_tool_metadata() -> None:
    own_orders = OwnOrders()
    final = json.loads(answer(1, 2))
    final["intent"] = "tracking"
    provider = ScriptedModelProvider(
        [
            ModelToolCall(
                request=ToolCallRequest(
                    tool_call_id="own-orders",
                    name="list_customer_orders",
                    arguments={},
                )
            ),
            ModelAnswer(content=json.dumps(final)),
        ]
    )
    result = await runtime(provider, own_orders).run(
        run_id=RUN_ID,
        user_message="查看我买的声音设备在路上哪一站",
        tool_context=TOOL_CONTEXT,
        task_mode="aftersales",
    )
    assert isinstance(result, AgentRunSuccess) and result.presentation is not None
    task = next(block for block in result.presentation.blocks if block.kind == "agent_task")
    assert task.data.intent == "tracking"
