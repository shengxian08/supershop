"""Canonical synthetic fixtures and supported prompts; no database or network I/O."""

# Chinese punctuation is part of the exact documented prompts and synthetic names.
# ruff: noqa: RUF001

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from uuid import UUID

DEMO_TENANT_A = UUID("d1000000-0000-4000-8000-000000000001")
DEMO_TENANT_B = UUID("d1000000-0000-4000-8000-000000000002")
DEMO_CUSTOMER = UUID("d2000000-0000-4000-8000-000000000001")
DEMO_OTHER_CUSTOMER = UUID("d2000000-0000-4000-8000-000000000002")
DEMO_SUBJECT = "demo:portfolio-customer"
DEMO_PRODUCT = UUID("d3000000-0000-4000-8000-000000000001")
DEMO_WIRED_PRODUCT = UUID("d3000000-0000-4000-8000-000000000002")
DEMO_INACTIVE_PRODUCT = UUID("d3000000-0000-4000-8000-000000000003")
DEMO_FOREIGN_PRODUCT = UUID("d3000000-0000-4000-8000-000000000099")
# d4 = orders, d5 = shipments, d6 = shipment events; all IDs are tenant-scoped.
DEMO_ORDER = UUID("d4000000-0000-4000-8000-000000000001")
DEMO_OTHER_ORDER = UUID("d4000000-0000-4000-8000-000000000002")
DEMO_SHIPMENT = UUID("d5000000-0000-4000-8000-000000000001")
DEMO_SHIPMENT_EVENT = UUID("d6000000-0000-4000-8000-000000000001")
DEMO_ORDER_NO = "DEMO-10086"
DEMO_OTHER_ORDER_NO = "DEMO-OTHER-10087"
DEMO_SKU = "DEMO-HEADPHONES-01"
DEMO_TENANTS = frozenset((DEMO_TENANT_A, DEMO_TENANT_B))
DEMO_CREATED_AT = datetime(2026, 8, 1, 8, tzinfo=UTC)
DEMO_SHIPPED_AT = datetime(2026, 8, 2, 8, tzinfo=UTC)
DEMO_EVENT_AT = datetime(2026, 8, 2, 12, tzinfo=UTC)
DEMO_ETA = datetime(2026, 8, 4, 12, tzinfo=UTC)
DEMO_PROMPTS = (
    "搜索耳机。",
    f"查看商品 {DEMO_PRODUCT} 的详情。",
    f"查看订单 {DEMO_ORDER_NO} 的详情。",
    f"查看订单 {DEMO_ORDER_NO} 的物流。",
    f"搜索耳机，查看商品详情，再查询订单 {DEMO_ORDER_NO} 的详情和物流。",
    f"查看订单 {DEMO_OTHER_ORDER_NO} 的详情。",
    f"查看商品 {DEMO_FOREIGN_PRODUCT} 的详情。",
    f"查看商品 {DEMO_INACTIVE_PRODUCT} 的详情。",
    f"查看商品 {DEMO_WIRED_PRODUCT} 的详情。",
)

type FixtureValue = UUID | datetime | str | int | bool | None


@dataclass(frozen=True, slots=True)
class FixtureRecord:
    table: str
    values: Mapping[str, FixtureValue]


def _record(table: str, **values: FixtureValue) -> FixtureRecord:
    return FixtureRecord(table, MappingProxyType(values))


def fixture_records(tenant_id: UUID) -> tuple[FixtureRecord, ...]:
    if tenant_id not in DEMO_TENANTS:
        raise ValueError("Unknown demo tenant")
    is_b = tenant_id == DEMO_TENANT_B
    name = "Demo B 无线耳机" if is_b else "Demo 无线耳机"
    historical = 35_900 if is_b else 25_900
    products = [
        _record(
            "products",
            tenant_id=tenant_id,
            id=DEMO_PRODUCT,
            sku=DEMO_SKU,
            name=name,
            description="Demo 合成商品，用于演示当前目录与历史订单的区别。",
            price_minor=39_900 if is_b else 29_900,
            currency="CNY",
            is_active=True,
        ),
        _record(
            "products",
            tenant_id=tenant_id,
            id=DEMO_WIRED_PRODUCT,
            sku="DEMO-HEADPHONES-02",
            name="Demo B 有线耳机" if is_b else "Demo 有线耳机",
            description="Demo 合成有线商品。",
            price_minor=9900,
            currency="CNY",
            is_active=True,
        ),
        _record(
            "products",
            tenant_id=tenant_id,
            id=DEMO_INACTIVE_PRODUCT,
            sku="DEMO-HEADPHONES-03",
            name="Demo 已下架耳机",
            description="Demo 下架资源隔离测试。",
            price_minor=1000,
            currency="CNY",
            is_active=False,
        ),
    ]
    if is_b:
        products.append(
            _record(
                "products",
                tenant_id=tenant_id,
                id=DEMO_FOREIGN_PRODUCT,
                sku="DEMO-HEADPHONES-99",
                name="Demo B 专属耳机",
                description="Demo 仅租户 B 可见。",
                price_minor=49900,
                currency="CNY",
                is_active=True,
            )
        )
    return (
        _record("tenants", id=tenant_id),
        _record("customers", tenant_id=tenant_id, id=DEMO_CUSTOMER),
        _record("customers", tenant_id=tenant_id, id=DEMO_OTHER_CUSTOMER),
        *products,
        _record(
            "orders",
            tenant_id=tenant_id,
            id=DEMO_ORDER,
            customer_id=DEMO_CUSTOMER,
            order_no=DEMO_ORDER_NO,
            status="shipped",
            created_at=DEMO_CREATED_AT,
            currency="CNY",
            total_amount_minor=historical,
        ),
        _record(
            "orders",
            tenant_id=tenant_id,
            id=DEMO_OTHER_ORDER,
            customer_id=DEMO_OTHER_CUSTOMER,
            order_no=DEMO_OTHER_ORDER_NO,
            status="paid",
            created_at=DEMO_CREATED_AT,
            currency="CNY",
            total_amount_minor=9900,
        ),
        _record(
            "order_items",
            tenant_id=tenant_id,
            order_id=DEMO_ORDER,
            line_no=1,
            sku_snapshot=DEMO_SKU,
            product_name_snapshot=f"{name}（下单快照）",
            quantity=1,
            unit_price_minor=historical,
        ),
        _record(
            "order_items",
            tenant_id=tenant_id,
            order_id=DEMO_OTHER_ORDER,
            line_no=1,
            sku_snapshot="DEMO-HEADPHONES-02",
            product_name_snapshot="Demo 他人订单快照",
            quantity=1,
            unit_price_minor=9900,
        ),
        _record(
            "shipments",
            tenant_id=tenant_id,
            id=DEMO_SHIPMENT,
            order_id=DEMO_ORDER,
            carrier="Demo Express",
            tracking_number="DEMO-TRACK-10086",
            status="in_transit",
            estimated_delivery_at=DEMO_ETA,
            created_at=DEMO_SHIPPED_AT,
        ),
        _record(
            "shipment_events",
            tenant_id=tenant_id,
            id=DEMO_SHIPMENT_EVENT,
            shipment_id=DEMO_SHIPMENT,
            description="Demo 包裹已到达演示中转站。",
            occurred_at=DEMO_EVENT_AT,
            location="Demo 合成中转站",
        ),
    )
