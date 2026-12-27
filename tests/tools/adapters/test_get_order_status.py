from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from ecommerce_agent.modules.ordering.models import (
    OrderStatus,
    OrderStatusView,
    ShipmentEventView,
    ShipmentStatus,
    ShipmentView,
)
from ecommerce_agent.modules.ordering.queries import OrderQueryService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_order_status import GetOrderStatusTool
from ecommerce_agent.tools.contracts import ExecutableTool, JsonValue, ToolContext
from ecommerce_agent.tools.errors import (
    ToolArgumentValidationError,
    ToolRejectedError,
)
from ecommerce_agent.tools.schemas.order_status import (
    GetOrderStatusOutput,
    ShipmentEventOutput,
    ShipmentOutput,
)
from tests.fakes.order_queries import FakeOrderQueryRepository, FakeOrderStatusRecord

TENANT_A = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_A = UUID("00000000-0000-0000-0000-000000000101")


def shipped_view() -> OrderStatusView:
    return OrderStatusView(
        order_no="10086",
        status=OrderStatus.SHIPPED,
        shipment=ShipmentView(
            carrier="SF Express",
            tracking_number="SF1234567890",
            status=ShipmentStatus.IN_TRANSIT,
            latest_event=ShipmentEventView(
                description="Arrived at Shanghai distribution center",
                occurred_at=datetime(2026, 8, 31, 2, 30, tzinfo=UTC),
                location="Shanghai",
            ),
            estimated_delivery_at=datetime(2026, 9, 1, 10, 0, tzinfo=UTC),
        ),
    )


def build_tool(*records: FakeOrderStatusRecord) -> GetOrderStatusTool:
    repository = FakeOrderQueryRepository(records)
    return GetOrderStatusTool(OrderQueryService(repository))


def accepts_executable_tool(tool: ExecutableTool) -> ExecutableTool:
    return tool


def test_definition_exposes_only_order_number_as_model_input() -> None:
    tool = build_tool()
    schema_text = str(tool.definition.input_schema)

    assert tool.definition.name == "get_order_status"
    assert "order_no" in schema_text
    assert "tenant_id" not in schema_text
    assert "customer_id" not in schema_text
    assert "'additionalProperties': False" in schema_text
    assert accepts_executable_tool(tool) is tool


def test_shipment_timestamps_require_timezone_information() -> None:
    aware_event = ShipmentEventOutput(
        description="Arrived at Shanghai distribution center",
        occurred_at=datetime(2026, 8, 31, 2, 30, tzinfo=UTC),
        location="Shanghai",
    )
    aware_shipment = ShipmentOutput(
        carrier="SF Express",
        tracking_number="SF1234567890",
        status=ShipmentStatus.IN_TRANSIT,
        estimated_delivery_at=datetime(2026, 9, 1, 10, 0, tzinfo=UTC),
    )

    assert aware_event.occurred_at.tzinfo is UTC
    assert aware_shipment.estimated_delivery_at is not None
    assert aware_shipment.estimated_delivery_at.tzinfo is UTC

    with pytest.raises(ValidationError):
        ShipmentEventOutput(
            description="Arrived at Shanghai distribution center",
            occurred_at=datetime(2026, 8, 31, 2, 30),
            location="Shanghai",
        )
    with pytest.raises(ValidationError):
        ShipmentOutput(
            carrier="SF Express",
            tracking_number="SF1234567890",
            status=ShipmentStatus.IN_TRANSIT,
            estimated_delivery_at=datetime(2026, 9, 1, 10, 0),
        )


@pytest.mark.asyncio
async def test_valid_arguments_use_server_actor_and_map_typed_output() -> None:
    tool = build_tool(FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, shipped_view()))

    output = await tool.invoke(
        context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
        arguments={"order_no": " 10086 "},
    )

    assert output == GetOrderStatusOutput(
        order_no="10086",
        status=OrderStatus.SHIPPED,
        shipment=ShipmentOutput(
            carrier="SF Express",
            tracking_number="SF1234567890",
            status=ShipmentStatus.IN_TRANSIT,
            latest_event=ShipmentEventOutput(
                description="Arrived at Shanghai distribution center",
                occurred_at=datetime(2026, 8, 31, 2, 30, tzinfo=UTC),
                location="Shanghai",
            ),
            estimated_delivery_at=datetime(2026, 9, 1, 10, 0, tzinfo=UTC),
        ),
    )


BAD_ARGUMENTS: tuple[dict[str, JsonValue], ...] = (
    {},
    {"order_no": ""},
    {"order_no": "   "},
    {"order_no": "x" * 65},
)


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", BAD_ARGUMENTS)
async def test_missing_blank_or_oversized_order_number_is_rejected(
    arguments: dict[str, JsonValue],
) -> None:
    tool = build_tool()

    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(
            context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
            arguments=arguments,
        )


@pytest.mark.asyncio
async def test_model_supplied_identity_fields_are_rejected() -> None:
    repository = FakeOrderQueryRepository(
        [FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, shipped_view())]
    )
    tool = GetOrderStatusTool(OrderQueryService(repository))

    with pytest.raises(ToolArgumentValidationError):
        await tool.invoke(
            context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
            arguments={
                "order_no": "10086",
                "tenant_id": str(TENANT_A),
                "customer_id": str(CUSTOMER_A),
            },
        )

    assert repository.calls == []


@pytest.mark.asyncio
async def test_order_without_shipment_maps_to_null_shipment() -> None:
    view = OrderStatusView(
        order_no="10087",
        status=OrderStatus.PROCESSING,
        shipment=None,
    )
    tool = build_tool(FakeOrderStatusRecord(TENANT_A, CUSTOMER_A, view))

    output = await tool.invoke(
        context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
        arguments={"order_no": "10087"},
    )

    assert output.shipment is None


@pytest.mark.asyncio
async def test_missing_or_unauthorized_order_becomes_sanitized_tool_rejection() -> None:
    tool = build_tool()

    with pytest.raises(ToolRejectedError) as captured:
        await tool.invoke(
            context=ToolContext(actor=ActorContext(TENANT_A, CUSTOMER_A)),
            arguments={"order_no": "10086"},
        )

    assert captured.value.code == "ORDER_NOT_FOUND"
    assert captured.value.message == "Order was not found."
    assert captured.value.retryable is False
