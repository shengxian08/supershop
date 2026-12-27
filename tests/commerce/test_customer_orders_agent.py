import importlib
import importlib.util
from datetime import UTC, datetime, timedelta
from types import ModuleType
from typing import cast
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.purchasing import (
    PurchaseError,
    PurchaseLine,
    PurchaseOrder,
    PurchaseOrderPage,
    PurchaseScope,
    PurchasingRepository,
    ShippingAddress,
    scope,
)
from ecommerce_agent.security.actor import ActorContext

OBSERVED_AT = datetime(2026, 10, 10, 8, tzinfo=UTC)
ACTOR = ActorContext(uuid4(), uuid4(), "customer-subject")


def customer_orders() -> ModuleType:
    name = "ecommerce_agent.commerce.customer_orders"
    assert importlib.util.find_spec(name) is not None, "Customer order service must exist"
    return importlib.import_module(name)


def order(index: int = 1, *, line_count: int = 1) -> PurchaseOrder:
    return PurchaseOrder(
        order_id=UUID(int=index),
        order_no=f"PUBLIC-{index}",
        status="paid",
        currency="CNY",
        total_amount_minor=29_900 * line_count,
        items=tuple(
            PurchaseLine(
                product_id=uuid4(),
                sku=f"SKU-{line}",
                name=f"公开商品 {line}",
                quantity=1,
                unit_price_minor=29_900,
                line_total_minor=29_900,
                currency="CNY",
            )
            for line in range(line_count)
        ),
        shipping=ShippingAddress(
            recipient="PRIVATE_RECIPIENT",
            phone="PRIVATE_PHONE",
            country="CN",
            region="PRIVATE_REGION",
            city="PRIVATE_CITY",
            address_line="PRIVATE_ADDRESS",
            postal_code="PRIVATE_POSTAL",
        ),
        created_at=OBSERVED_AT - timedelta(days=1, seconds=index),
        expires_at=OBSERVED_AT + timedelta(days=1),
        cancelled_reason=None,
    )


class OrderRepository:
    def __init__(self, page: PurchaseOrderPage) -> None:
        self.page = page
        self.calls: list[tuple[PurchaseScope, UUID | None]] = []

    async def orders(self, who: PurchaseScope, cursor: UUID | None = None) -> PurchaseOrderPage:
        self.calls.append((who, cursor))
        return self.page


@pytest.mark.parametrize("limit", [True, False, "5", 0, 9, 1.5, None, -1])
def test_query_has_a_strict_bounded_limit(limit: object) -> None:
    module = customer_orders()
    with pytest.raises(ValidationError):
        module.CustomerOrdersQuery.model_validate({"limit": limit})


def test_query_defaults_and_uuid_cursor() -> None:
    module = customer_orders()
    assert module.CustomerOrdersQuery().limit == 5
    assert module.CustomerOrdersQuery().cursor is None
    for limit in (1, 8):
        assert module.CustomerOrdersQuery(limit=limit).limit == limit
    cursor = uuid4()
    assert module.CustomerOrdersQuery(cursor=str(cursor)).cursor == cursor
    with pytest.raises(ValidationError):
        module.CustomerOrdersQuery(cursor="PUBLIC-ORDER-NUMBER")


@pytest.mark.parametrize(
    "authority",
    [
        {"tenant_id": str(uuid4())},
        {"customer_id": str(uuid4())},
        {"subject": "other-owner"},
        {"actor_subject": "other-owner"},
        {"role": "catalog_manager"},
        {"actor": {"customer_id": str(uuid4())}},
        {"include_private": True},
    ],
)
def test_query_cannot_supply_identity_or_grant_a_role(authority: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        customer_orders().CustomerOrdersQuery.model_validate(authority)


@pytest.mark.asyncio
async def test_read_projects_public_summary_and_six_product_ids_without_private_data() -> None:
    module = customer_orders()
    original = order(line_count=9)
    repository = OrderRepository(
        PurchaseOrderPage(items=(original,), has_more=False, next_cursor=None)
    )
    service = module.CustomerOrderService(
        cast(PurchasingRepository, repository), clock=lambda: OBSERVED_AT
    )
    result = await service.read(ACTOR, module.CustomerOrdersQuery())
    assert repository.calls == [(scope(ACTOR), None)]
    assert result.observed_at == OBSERVED_AT
    assert result.items[0].model_dump(mode="json") == {
        "order_id": str(original.order_id),
        "order_no": original.order_no,
        "status": "paid",
        "currency": "CNY",
        "total_amount_minor": original.total_amount_minor,
        "created_at": original.created_at.isoformat().replace("+00:00", "Z"),
        "item_names": [f"公开商品 {line}" for line in range(6)],
        "item_products": [
            {"product_id": str(item.product_id), "name": item.name}
            for item in original.items[:6]
        ],
    }
    serialized = result.model_dump_json()
    assert "PRIVATE_" not in serialized
    for private_field in ("shipping", "address_line", "phone", "recipient", "actor_subject"):
        assert private_field not in serialized
    assert result.has_more is False and result.next_cursor is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("count", "limit", "repository_has_more", "expected_has_more"),
    [
        (0, 5, False, False),
        (4, 5, False, False),
        (5, 5, False, False),
        (6, 5, False, True),
        (20, 8, False, True),
        (3, 3, True, True),
        (8, 8, True, True),
    ],
)
async def test_bounded_pagination_uses_last_shown_order_not_repository_cursor(
    count: int, limit: int, repository_has_more: bool, expected_has_more: bool
) -> None:
    module = customer_orders()
    rows = tuple(order(index + 1) for index in range(count))
    repository = OrderRepository(
        PurchaseOrderPage(
            items=rows,
            has_more=repository_has_more,
            next_cursor=str(rows[-1].order_id) if repository_has_more else None,
        )
    )
    cursor = uuid4()
    result = await module.CustomerOrderService(cast(PurchasingRepository, repository)).read(
        ACTOR, module.CustomerOrdersQuery(cursor=cursor, limit=limit)
    )
    assert [item.order_id for item in result.items] == [item.order_id for item in rows[:limit]]
    assert len(result.items) <= 8
    assert result.has_more is expected_has_more
    assert result.next_cursor == (
        str(rows[min(count, limit) - 1].order_id) if expected_has_more else None
    )
    assert repository.calls[0] == (scope(ACTOR), cursor)
    assert result.observed_at.tzinfo is not None


@pytest.mark.asyncio
async def test_missing_server_owned_subject_is_denied_before_reading_orders() -> None:
    module = customer_orders()
    repository = OrderRepository(
        PurchaseOrderPage(items=(order(),), has_more=False, next_cursor=None)
    )
    actor = ActorContext(ACTOR.tenant_id, ACTOR.customer_id)
    with pytest.raises(PurchaseError) as error:
        await module.CustomerOrderService(cast(PurchasingRepository, repository)).read(
            actor, module.CustomerOrdersQuery()
        )
    assert error.value.code == "PURCHASE_FORBIDDEN"
    assert repository.calls == []


@pytest.mark.asyncio
async def test_read_queries_current_state_each_time_and_rejects_a_naive_clock() -> None:
    module = customer_orders()
    repository = OrderRepository(
        PurchaseOrderPage(items=(order(),), has_more=False, next_cursor=None)
    )
    service = module.CustomerOrderService(
        cast(PurchasingRepository, repository), clock=lambda: OBSERVED_AT
    )
    assert (await service.read(ACTOR, module.CustomerOrdersQuery())).items[0].status == "paid"
    repository.page = repository.page.model_copy(
        update={
            "items": (repository.page.items[0].model_copy(update={"status": "refunded"}),),
        }
    )
    assert (await service.read(ACTOR, module.CustomerOrdersQuery())).items[0].status == "refunded"
    assert len(repository.calls) == 2
    invalid_clock = module.CustomerOrderService(
        cast(PurchasingRepository, repository), clock=lambda: OBSERVED_AT.replace(tzinfo=None)
    )
    with pytest.raises(ValidationError):
        await invalid_clock.read(ACTOR, module.CustomerOrdersQuery())


def test_public_summary_rejects_invalid_money_dates_and_unbounded_names() -> None:
    module = customer_orders()
    data: dict[str, object] = {
        "order_id": uuid4(),
        "order_no": "PUBLIC-1",
        "status": "paid",
        "currency": "CNY",
        "total_amount_minor": 29900,
        "created_at": OBSERVED_AT,
        "item_names": ["公开商品"],
    }
    assert module.CustomerOrderSummary.model_validate(data).total_amount_minor == 29900
    assert module.CustomerOrderSummary.model_validate(data).item_products is None
    for fields in (
        {"order_no": "x" * 65},
        {"currency": "cny"},
        {"currency": "CN"},
        {"total_amount_minor": -1},
        {"total_amount_minor": True},
        {"total_amount_minor": "29900"},
        {"created_at": OBSERVED_AT.replace(tzinfo=None)},
        {"item_names": ["商品"] * 7},
        {"item_products": [{"product_id": uuid4(), "name": "商品"}] * 7},
        {"item_products": [{"product_id": "invalid", "name": "商品"}]},
        {"item_products": [{"product_id": uuid4(), "name": ""}]},
        {"item_products": [{"product_id": uuid4(), "name": "x" * 201}]},
        {"item_products": [{"product_id": uuid4(), "name": "商品", "shipping": {}}]},
        {"shipping": {"phone": "PRIVATE_PHONE"}},
    ):
        with pytest.raises(ValidationError):
            module.CustomerOrderSummary.model_validate({**data, **fields})


def test_result_has_bounded_rows_and_consistent_pagination() -> None:
    module = customer_orders()
    summary = module.CustomerOrderSummary(
        order_id=uuid4(),
        order_no="PUBLIC-1",
        status="paid",
        currency="CNY",
        total_amount_minor=29900,
        created_at=OBSERVED_AT,
        item_names=("商品",),
    )
    assert module.CustomerOrders(
        items=(summary,), has_more=False, next_cursor=None, observed_at=OBSERVED_AT
    )
    for fields in (
        {"items": (summary,) * 9},
        {"observed_at": OBSERVED_AT.replace(tzinfo=None)},
        {"has_more": True},
        {"next_cursor": str(summary.order_id)},
        {"has_more": "false"},
    ):
        with pytest.raises(ValidationError):
            module.CustomerOrders.model_validate(
                {
                    "items": (summary,),
                    "has_more": False,
                    "next_cursor": None,
                    "observed_at": OBSERVED_AT,
                    **fields,
                }
            )


def test_phase_cursor_input_and_summary_keep_original_queue_bucket() -> None:
    module = customer_orders()
    identifier = uuid4()
    for phase in (0, 1, 2):
        value = f"{phase}:{identifier}"
        assert module.CustomerOrdersQuery(cursor=value).cursor == value
    with pytest.raises(ValidationError):
        module.CustomerOrdersQuery(cursor=f"3:{identifier}")
