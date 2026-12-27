from datetime import UTC, datetime
from uuid import UUID

import pytest

from ecommerce_agent.modules.ordering.models import OrderItemView, OrderStatus, OrderView
from ecommerce_agent.modules.ordering.queries import OrderQueryService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_order import GetOrderTool
from ecommerce_agent.tools.contracts import ExecutableTool, JsonValue, ToolContext
from ecommerce_agent.tools.errors import ToolArgumentValidationError, ToolRejectedError
from ecommerce_agent.tools.schemas.order import GetOrderOutput, OrderItemOutput
from tests.fakes.order_queries import FakeOrderDetailRecord, FakeOrderQueryRepository

TENANT_A = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_A = UUID("00000000-0000-0000-0000-000000000101")


def detail_view() -> OrderView:
    return OrderView(
        order_no="10086",
        status=OrderStatus.SHIPPED,
        created_at=datetime(2026, 8, 30, 1, 0, tzinfo=UTC),
        currency="CNY",
        total_amount_minor=12_345,
        items=(
            OrderItemView(
                line_no=1,
                sku_snapshot="SKU-1",
                product_name_snapshot="First product",
                quantity=2,
                unit_price_minor=4_000,
            ),
        ),
        items_has_more=False,
    )


def build_tool(*records: FakeOrderDetailRecord) -> GetOrderTool:
    return GetOrderTool(OrderQueryService(FakeOrderQueryRepository(detail_records=records)))


def accepts_executable_tool(tool: ExecutableTool) -> ExecutableTool:
    return tool


def test_definition_exposes_only_order_number_as_model_input() -> None:
    tool = build_tool()
    schema_text = str(tool.definition.input_schema)

    assert tool.definition.name == "get_order"
    assert "order_no" in schema_text
    assert "tenant_id" not in schema_text
    assert "customer_id" not in schema_text
    assert "'additionalProperties': False" in schema_text
    assert accepts_executable_tool(tool) is tool


@pytest.mark.asyncio
async def test_valid_arguments_use_server_actor_and_map_snapshot_output() -> None:
    tool = build_tool(FakeOrderDetailRecord(TENANT_A, CUSTOMER_A, detail_view()))

    output = await tool.invoke(
        context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
        arguments={"order_no": " 10086 "},
    )

    assert output == GetOrderOutput(
        order_no="10086",
        status=OrderStatus.SHIPPED,
        created_at=datetime(2026, 8, 30, 1, 0, tzinfo=UTC),
        currency="CNY",
        total_amount_minor=12_345,
        items=(
            OrderItemOutput(
                line_no=1,
                sku_snapshot="SKU-1",
                product_name_snapshot="First product",
                quantity=2,
                unit_price_minor=4_000,
            ),
        ),
        items_has_more=False,
    )


BAD_ARGUMENTS: tuple[dict[str, JsonValue], ...] = (
    {},
    {"order_no": ""},
    {"order_no": "   "},
    {"order_no": "x" * 65},
    {"order_no": 10086},
)


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", BAD_ARGUMENTS)
async def test_malformed_order_number_is_rejected(
    arguments: dict[str, JsonValue],
) -> None:
    with pytest.raises(ToolArgumentValidationError):
        await build_tool().invoke(
            context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
            arguments=arguments,
        )


@pytest.mark.asyncio
async def test_model_supplied_identity_fields_are_rejected() -> None:
    repository = FakeOrderQueryRepository(
        detail_records=[FakeOrderDetailRecord(TENANT_A, CUSTOMER_A, detail_view())]
    )
    tool = GetOrderTool(OrderQueryService(repository))

    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(
            context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
            arguments={
                "order_no": "10086",
                "tenant_id": str(TENANT_A),
                "customer_id": str(CUSTOMER_A),
            },
        )

    assert repository.detail_calls == []


@pytest.mark.asyncio
async def test_missing_or_unauthorized_order_becomes_sanitized_tool_rejection() -> None:
    with pytest.raises(ToolRejectedError) as captured:
        await build_tool().invoke(
            context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
            arguments={"order_no": "10086"},
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert captured.value.message == "Order was not found."
    assert captured.value.retryable is False
