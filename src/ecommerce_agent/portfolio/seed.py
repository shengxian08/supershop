"""Idempotent synthetic commerce seed for the isolated portfolio Demo."""
# ruff: noqa: RUF001

import asyncio
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.assets import ImageAssetService
from ecommerce_agent.infrastructure.database.merchant_notification_models import (
    MerchantOrderNotificationRow,
)
from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipEventRow,
    CatalogMembershipRow,
    CustomerRow,
    ImageAssetRow,
    OrderItemRow,
    OrderRow,
    ProductDraftRow,
    ProductRow,
    TenantRow,
)
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing_models import (
    CheckoutRow,
    InventoryRow,
    PurchaseCartRow,
    StockReservationRow,
)
from ecommerce_agent.media.assets import AssetError, BlobKey, BlobStore
from ecommerce_agent.portfolio.catalog_seed import (
    DRAFT_SPECIFICATIONS,
    PRODUCTS,
    SeedProduct,
    verified_image,
    verified_png_bytes,
)
from ecommerce_agent.portfolio.fixtures import (
    PORTFOLIO_CHECKOUT_TRACE_ID,
    PORTFOLIO_CUSTOMER,
    PORTFOLIO_CUSTOMER_ID,
    PORTFOLIO_DRAFT_PRODUCT_ID,
    PORTFOLIO_MEMBERSHIP_EVENT_ID,
    PORTFOLIO_MERCHANT,
    PORTFOLIO_MERCHANT_ID,
    PORTFOLIO_ORDER_ID,
    PORTFOLIO_ORDER_NO,
    PORTFOLIO_PAYMENT_ID,
    PORTFOLIO_PAYMENT_REQUEST_ID,
    PORTFOLIO_PRODUCT_ID,
    PORTFOLIO_PRODUCT_NAME,
    PORTFOLIO_SHIPPING,
    PORTFOLIO_TENANT_ID,
)

SEED_FAILURE_MESSAGE = "Portfolio Demo seed failed; no production data was changed."
_CREATED = datetime(2026, 9, 1, 2, tzinfo=UTC)
_PAID = datetime(2026, 9, 1, 2, 5, tzinfo=UTC)
_SHIPPING_SNAPSHOT: dict[str, object] = PORTFOLIO_SHIPPING
_ORDER_ITEM_SNAPSHOT: dict[str, object] = {
    "product_id": str(PORTFOLIO_PRODUCT_ID),
    "sku": "QL-ANC-01",
    "name": PORTFOLIO_PRODUCT_NAME,
    "quantity": 1,
    "unit_price_minor": 29_900,
    "line_total_minor": 29_900,
    "currency": "CNY",
}


class PortfolioSeedError(Exception):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__(SEED_FAILURE_MESSAGE + (f" {detail}" if detail else ""))


async def _already_complete(session: AsyncSession) -> bool:
    customer = await session.get(CustomerRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_CUSTOMER_ID))
    merchant = await session.get(CustomerRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_MERCHANT_ID))
    product = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID))
    draft_product = await session.get(ProductRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID))
    product_draft = await session.get(ProductDraftRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID))
    draft_product_draft = await session.get(
        ProductDraftRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID)
    )
    product_inventory = await session.get(InventoryRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PRODUCT_ID))
    draft_inventory = await session.get(
        InventoryRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_DRAFT_PRODUCT_ID)
    )
    cart = await session.get(
        PurchaseCartRow,
        (PORTFOLIO_TENANT_ID, PORTFOLIO_CUSTOMER_ID, PORTFOLIO_CUSTOMER.subject),
    )
    order = await session.get(OrderRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID))
    order_item = await session.get(OrderItemRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID, 1))
    checkout = await session.get(CheckoutRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID))
    reservation = await session.get(
        StockReservationRow,
        (PORTFOLIO_TENANT_ID, PORTFOLIO_ORDER_ID, PORTFOLIO_PRODUCT_ID),
    )
    payment = await session.get(PaymentRow, (PORTFOLIO_TENANT_ID, PORTFOLIO_PAYMENT_ID))
    membership = await session.get(
        CatalogMembershipRow,
        (PORTFOLIO_TENANT_ID, PORTFOLIO_MERCHANT_ID, PORTFOLIO_MERCHANT.subject),
    )
    membership_event = await session.get(
        CatalogMembershipEventRow,
        (PORTFOLIO_TENANT_ID, PORTFOLIO_MEMBERSHIP_EVENT_ID),
    )
    required = (
        customer,
        merchant,
        product,
        draft_product,
        product_draft,
        draft_product_draft,
        product_inventory,
        draft_inventory,
        cart,
        order,
        order_item,
        checkout,
        reservation,
        payment,
        membership,
        membership_event,
    )
    if not all(row is not None for row in required):
        return False

    # Validate immutable ownership, identifiers and historical snapshots. Mutable
    # values such as draft prices, inventory counters, cart contents and order
    # status are intentionally omitted so a restart preserves completed Demo work.
    return bool(
        product is not None
        and product.sku == "QL-ANC-01"
        and draft_product is not None
        and draft_product.sku == "QL-DOCK-01"
        and cart is not None
        and cart.actor_subject == PORTFOLIO_CUSTOMER.subject
        and order is not None
        and order.customer_id == PORTFOLIO_CUSTOMER_ID
        and order.order_no == PORTFOLIO_ORDER_NO
        and order.currency == "CNY"
        and order.total_amount_minor == 29_900
        and order_item is not None
        and order_item.sku_snapshot == "QL-ANC-01"
        and order_item.product_name_snapshot == PORTFOLIO_PRODUCT_NAME
        and order_item.quantity == 1
        and order_item.unit_price_minor == 29_900
        and checkout is not None
        and checkout.customer_id == PORTFOLIO_CUSTOMER_ID
        and checkout.actor_subject == PORTFOLIO_CUSTOMER.subject
        and checkout.trace_id == PORTFOLIO_CHECKOUT_TRACE_ID
        and checkout.shipping == _SHIPPING_SNAPSHOT
        and checkout.items == [_ORDER_ITEM_SNAPSHOT]
        and checkout.reservation_status == "consumed"
        and checkout.cancelled_reason is None
        and reservation is not None
        and reservation.quantity == 1
        and payment is not None
        and payment.order_id == PORTFOLIO_ORDER_ID
        and payment.customer_id == PORTFOLIO_CUSTOMER_ID
        and payment.actor_subject == PORTFOLIO_CUSTOMER.subject
        and payment.request_id == PORTFOLIO_PAYMENT_REQUEST_ID
        and payment.provider_key == "portfolio-synthetic-wechatpay"
        and payment.channel_account_key == "portfolio-synthetic-account"
        and payment.amount_minor == 29_900
        and payment.currency == "CNY"
        and payment.state == "paid"
        and payment.transaction_id == "SYNTHETIC-TRANSACTION-20260916"
        and membership is not None
        and membership.role == "catalog_manager"
        and membership.is_active
        and membership_event is not None
        and membership_event.customer_id == PORTFOLIO_MERCHANT_ID
        and membership_event.actor_subject == PORTFOLIO_MERCHANT.subject
        and membership_event.role == "catalog_manager"
        and membership_event.is_active
        and membership_event.reason == "作品集 Demo 合成商家授权"
    )


async def ensure_base_anchors(
    factory: async_sessionmaker[AsyncSession], *, timeout_seconds: float = 10
) -> None:
    """Create the fixed dataset once; later runs validate anchors and preserve Demo changes."""
    try:
        async with asyncio.timeout(timeout_seconds), factory.begin() as session:
            milliseconds = int(timeout_seconds * 1000)
            await session.execute(text(f"SET LOCAL statement_timeout = '{milliseconds}ms'"))
            await session.execute(text(f"SET LOCAL lock_timeout = '{milliseconds}ms'"))
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": "portfolio-demo-seed-v1"},
            )
            tenant = await session.get(TenantRow, PORTFOLIO_TENANT_ID)
            if tenant is not None:
                if not await _already_complete(session):
                    raise PortfolioSeedError()
                return

            session.add(TenantRow(id=PORTFOLIO_TENANT_ID))
            await session.flush()
            session.add_all(
                (
                    CustomerRow(tenant_id=PORTFOLIO_TENANT_ID, id=PORTFOLIO_CUSTOMER_ID),
                    CustomerRow(tenant_id=PORTFOLIO_TENANT_ID, id=PORTFOLIO_MERCHANT_ID),
                )
            )
            await session.flush()
            session.add_all(
                (
                    CatalogMembershipRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        customer_id=PORTFOLIO_MERCHANT_ID,
                        actor_subject=PORTFOLIO_MERCHANT.subject,
                        role="catalog_manager",
                        is_active=True,
                        created_at=_CREATED,
                        updated_at=_CREATED,
                    ),
                    CatalogMembershipEventRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        id=PORTFOLIO_MEMBERSHIP_EVENT_ID,
                        customer_id=PORTFOLIO_MERCHANT_ID,
                        actor_subject=PORTFOLIO_MERCHANT.subject,
                        role="catalog_manager",
                        is_active=True,
                        reason="作品集 Demo 合成商家授权",
                        occurred_at=_CREATED,
                    ),
                )
            )
            products = (
                ProductRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    id=PORTFOLIO_PRODUCT_ID,
                    sku="QL-ANC-01",
                    name=PORTFOLIO_PRODUCT_NAME,
                    description="用于演示 Agent 查询、购物车提案和受控写入的稳定合成商品。",
                    price_minor=29_900,
                    currency="CNY",
                    is_active=True,
                    version=1,
                    published_revision=1,
                    images=[],
                    created_at=_CREATED,
                    updated_at=_CREATED,
                ),
                ProductRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    id=PORTFOLIO_DRAFT_PRODUCT_ID,
                    sku="QL-DOCK-01",
                    name="青岚桌面充电座（合成草稿）",
                    description="用于演示商家草稿、发布状态和权限隔离。",
                    price_minor=12_900,
                    currency="CNY",
                    is_active=False,
                    version=1,
                    published_revision=None,
                    images=[],
                    specifications=DRAFT_SPECIFICATIONS.model_dump(
                        mode="json", exclude_defaults=True,
                    ),
                    created_at=_CREATED,
                    updated_at=_CREATED,
                ),
            )
            session.add_all(products)
            await session.flush()
            session.add_all(
                tuple(
                    ProductDraftRow(
                        tenant_id=row.tenant_id,
                        product_id=row.id,
                        name=row.name,
                        description=row.description,
                        price_minor=row.price_minor,
                        currency=row.currency,
                        revision=1,
                        images=[],
                        updated_at=_CREATED,
                    )
                    for row in products
                )
            )
            session.add_all(
                (
                    InventoryRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        product_id=PORTFOLIO_PRODUCT_ID,
                        on_hand=24,
                        reserved=0,
                        version=2,
                    ),
                    InventoryRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        product_id=PORTFOLIO_DRAFT_PRODUCT_ID,
                        on_hand=8,
                        reserved=0,
                        version=1,
                    ),
                    PurchaseCartRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        customer_id=PORTFOLIO_CUSTOMER_ID,
                        actor_subject=PORTFOLIO_CUSTOMER.subject,
                        version=0,
                    ),
                )
            )
            session.add(
                OrderRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    id=PORTFOLIO_ORDER_ID,
                    customer_id=PORTFOLIO_CUSTOMER_ID,
                    order_no=PORTFOLIO_ORDER_NO,
                    status="paid",
                    created_at=_CREATED,
                    currency="CNY",
                    total_amount_minor=29_900,
                )
            )
            await session.flush()
            session.add_all(
                (
                    OrderItemRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        order_id=PORTFOLIO_ORDER_ID,
                        line_no=1,
                        sku_snapshot="QL-ANC-01",
                        product_name_snapshot=PORTFOLIO_PRODUCT_NAME,
                        quantity=1,
                        unit_price_minor=29_900,
                    ),
                    CheckoutRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        order_id=PORTFOLIO_ORDER_ID,
                        customer_id=PORTFOLIO_CUSTOMER_ID,
                        actor_subject=PORTFOLIO_CUSTOMER.subject,
                        trace_id=PORTFOLIO_CHECKOUT_TRACE_ID,
                        shipping=_SHIPPING_SNAPSHOT,
                        items=[_ORDER_ITEM_SNAPSHOT],
                        created_at=_CREATED,
                        expires_at=_CREATED + timedelta(days=3650),
                        reservation_status="consumed",
                        cancelled_reason=None,
                    ),
                    StockReservationRow(
                        tenant_id=PORTFOLIO_TENANT_ID,
                        order_id=PORTFOLIO_ORDER_ID,
                        product_id=PORTFOLIO_PRODUCT_ID,
                        quantity=1,
                    ),
                )
            )
            await session.flush()
            session.add(
                PaymentRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    id=PORTFOLIO_PAYMENT_ID,
                    order_id=PORTFOLIO_ORDER_ID,
                    customer_id=PORTFOLIO_CUSTOMER_ID,
                    actor_subject=PORTFOLIO_CUSTOMER.subject,
                    request_id=PORTFOLIO_PAYMENT_REQUEST_ID,
                    provider_key="portfolio-synthetic-wechatpay",
                    channel_account_key="portfolio-synthetic-account",
                    channel_paid_at=_PAID,
                    amount_minor=29_900,
                    currency="CNY",
                    description="作品集 Demo 合成订单",
                    state="paid",
                    code_url=None,
                    transaction_id="SYNTHETIC-TRANSACTION-20260916",
                    cancel_requested=False,
                    cancel_reason=None,
                    failure_code=None,
                    attempts=1,
                    failures=0,
                    created_at=_CREATED,
                    updated_at=_PAID,
                    expires_at=_CREATED + timedelta(minutes=15),
                    submitted_at=_CREATED + timedelta(minutes=1),
                    next_attempt_at=_PAID,
                    lease=None,
                    lease_until=None,
                )
            )
            session.add(
                MerchantOrderNotificationRow(
                    tenant_id=PORTFOLIO_TENANT_ID,
                    order_id=PORTFOLIO_ORDER_ID,
                    occurred_at=_CREATED,
                )
            )
    except PortfolioSeedError:
        raise
    except Exception:
        raise PortfolioSeedError() from None


async def import_or_restore_demo_assets(
    factory: async_sessionmaker[AsyncSession],
    image_service: ImageAssetService,
    blob_store: BlobStore,
) -> dict[UUID, UUID]:
    assets: dict[UUID, UUID] = {}
    for product in PRODUCTS:
        if not product.has_image:
            continue
        assert product.image_sha256 is not None and product.image_byte_size is not None
        await verified_image(product)
        variants = {}
        for digest, size in product.known_png_variants():
            image = verified_png_bytes(product, digest, size)
            fingerprint = sha256(product.image_media_type.encode() + b"\0" + image.data).hexdigest()
            variants[fingerprint] = image
        canonical = verified_png_bytes(product, product.image_sha256, product.image_byte_size)
        async with factory() as session:
            existing = await session.scalar(
                select(ImageAssetRow).where(
                    ImageAssetRow.tenant_id == PORTFOLIO_TENANT_ID,
                    ImageAssetRow.customer_id == PORTFOLIO_MERCHANT_ID,
                    ImageAssetRow.actor_subject == PORTFOLIO_MERCHANT.subject,
                    ImageAssetRow.client_request_id == product.image_request_id,
                )
            )
            if existing is not None and (
                existing.request_fingerprint not in variants
                or existing.source != "upload"
                or not product.matches_normalized(existing.sha256, existing.byte_size)
            ):
                raise PortfolioSeedError()
            asset_id = existing.id if existing is not None and existing.status == "ready" else None
            upload_input = (
                variants[existing.request_fingerprint] if existing is not None else canonical
            )
        if asset_id is None:
            result = await image_service.upload(
                actor=PORTFOLIO_MERCHANT,
                client_request_id=product.image_request_id,
                trace_id=product.image_request_id,
                image=upload_input,
            )
            asset_id = result.asset.asset_id
        async with factory() as session:
            row = await session.get(ImageAssetRow, (PORTFOLIO_TENANT_ID, asset_id))
            if (
                row is None
                or row.status != "ready"
                or row.customer_id != PORTFOLIO_MERCHANT_ID
                or row.actor_subject != PORTFOLIO_MERCHANT.subject
                or row.client_request_id != product.image_request_id
                or row.request_fingerprint not in variants
                or row.source != "upload"
                or not product.matches_normalized(row.sha256, row.byte_size)
                or row.media_type != product.image_media_type
                or row.width != product.image_width
                or row.height != product.image_height
            ):
                raise PortfolioSeedError()
            key = BlobKey(row.tenant_id, row.blob_id)
            try:
                await blob_store.get(key, row.byte_size, row.sha256)
            except AssetError as exc:
                if exc.code != "ASSET_STORAGE_UNAVAILABLE":
                    raise
                # Immutable put restores an absent file at the SAME key. Existing
                # corrupt, retired, or unsafe files fail closed; nothing is overwritten.
                exact = verified_png_bytes(product, row.sha256, row.byte_size)
                await blob_store.put(key, exact.data, row.sha256)
            await blob_store.get(key, row.byte_size, row.sha256)
            assets[product.product_id] = row.id
    return assets


def _untouched_sample(
    product: ProductRow,
    draft: ProductDraftRow | None,
    entry: SeedProduct,
) -> bool:
    return bool(
        entry.sku
        in {
            "PF-DIG-HEADPHONES-LIGHT-01",
            "PF-DIG-HEADPHONES-TRAVEL-01",
            "PF-DIG-HEADPHONES-IN-EAR-01",
        }
        and product.sku == entry.sku
        and product.name == entry.name
        and product.description == entry.description
        and product.price_minor == entry.price_minor
        and product.category == entry.category
        and product.currency == "CNY"
        and product.version == 1
        and product.published_revision == 1
        and product.is_active
        and product.archived_at is None
        and product.images == []
        and product.updated_at == _CREATED
        and draft is not None
        and draft.revision == 1
        and draft.images == []
        and draft.name == entry.name
        and draft.description == entry.description
        and draft.price_minor == entry.price_minor
        and draft.currency == "CNY"
        and draft.category == entry.category
        and draft.updated_at == _CREATED
    )


def _untouched_original(product: ProductRow, draft: ProductDraftRow | None) -> bool:
    description = "用于演示 Agent 查询、购物车提案和受控写入的稳定合成商品。"
    return bool(
        product.version == 1
        and product.published_revision == 1
        and product.is_active
        and product.archived_at is None
        and product.sku == "QL-ANC-01"
        and product.name == PORTFOLIO_PRODUCT_NAME
        and product.description == description
        and product.price_minor == 29_900
        and product.currency == "CNY"
        and product.category in {"other", "digital"}
        and product.images == []
        and product.updated_at == _CREATED
        and draft is not None
        and draft.revision == 1
        and draft.images == []
        and draft.name == product.name
        and draft.description == description
        and draft.price_minor == 29_900
        and draft.currency == "CNY"
        and draft.category in {"other", "digital"}
        and draft.updated_at == _CREATED
    )


async def publish_missing_seed_products(
    factory: async_sessionmaker[AsyncSession],
    assets: dict[UUID, UUID],
    *,
    timeout_seconds: float = 10,
) -> None:
    async with asyncio.timeout(timeout_seconds), factory.begin() as session:
        milliseconds = int(timeout_seconds * 1000)
        await session.execute(text(f"SET LOCAL statement_timeout = '{milliseconds}ms'"))
        await session.execute(text(f"SET LOCAL lock_timeout = '{milliseconds}ms'"))
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": "portfolio-demo-seed-v1"},
        )
        for entry in PRODUCTS:
            collision = await session.scalar(
                select(ProductRow).where(
                    ProductRow.tenant_id == PORTFOLIO_TENANT_ID,
                    ProductRow.sku == entry.sku,
                    ProductRow.id != entry.product_id,
                )
            )
            if collision is not None:
                raise PortfolioSeedError(f"Reserved SKU conflict: {entry.sku}")
            row = await session.get(
                ProductRow, (PORTFOLIO_TENANT_ID, entry.product_id), with_for_update=True
            )
            images = (
                [{"asset_id": str(assets[entry.product_id]), "alt": entry.image_alt}]
                if entry.has_image
                else []
            )
            if row is not None:
                if entry.sku.startswith("PF-DIG-HEADPHONES-"):
                    sample_draft = await session.get(
                        ProductDraftRow,
                        (PORTFOLIO_TENANT_ID, row.id),
                        with_for_update=True,
                    )
                    if _untouched_sample(row, sample_draft, entry):
                        assert sample_draft is not None
                        row.images = sample_draft.images = images
                if (
                    not row.specifications
                    and row.sku == entry.sku
                    and row.name == entry.name
                    and row.description == entry.description
                    and row.price_minor == entry.price_minor
                    and row.currency == "CNY"
                    and row.category == entry.category
                    and row.version == 1
                    and row.published_revision == 1
                ):
                    row.specifications = entry.specifications.model_dump(
                        mode="json",
                        exclude_defaults=True,
                    )
                if row.id == PORTFOLIO_PRODUCT_ID:
                    draft = await session.get(
                        ProductDraftRow, (PORTFOLIO_TENANT_ID, row.id), with_for_update=True
                    )
                    if _untouched_original(row, draft):
                        assert draft is not None
                        row.images = draft.images = images
                        row.description = draft.description = entry.description
                        row.category = draft.category = entry.category
                        if not row.specifications:
                            row.specifications = entry.specifications.model_dump(
                                mode="json",
                                exclude_defaults=True,
                            )
                continue
            row = ProductRow(
                tenant_id=PORTFOLIO_TENANT_ID,
                id=entry.product_id,
                sku=entry.sku,
                name=entry.name,
                description=entry.description,
                price_minor=entry.price_minor,
                currency="CNY",
                category=entry.category,
                is_active=True,
                version=1,
                published_revision=1,
                images=images,
                created_at=_CREATED,
                updated_at=_CREATED,
                specifications=entry.specifications.model_dump(mode="json", exclude_defaults=True),
            )
            session.add(row)
            await session.flush()
            session.add_all(
                (
                    ProductDraftRow(
                        tenant_id=row.tenant_id,
                        product_id=row.id,
                        name=row.name,
                        description=row.description,
                        price_minor=row.price_minor,
                        currency="CNY",
                        category=row.category,
                        revision=1,
                        images=images,
                        updated_at=_CREATED,
                    ),
                    InventoryRow(
                        tenant_id=row.tenant_id,
                        product_id=row.id,
                        on_hand=entry.on_hand,
                        reserved=0,
                        version=1,
                    ),
                )
            )


async def seed_portfolio_demo(
    factory: async_sessionmaker[AsyncSession],
    *,
    image_service: ImageAssetService,
    blob_store: BlobStore,
    timeout_seconds: float = 10,
) -> None:
    """Resume anchors, verified local assets, then one atomic catalog publication."""
    try:
        await ensure_base_anchors(factory, timeout_seconds=timeout_seconds)
        assets = await import_or_restore_demo_assets(factory, image_service, blob_store)
        await publish_missing_seed_products(factory, assets, timeout_seconds=timeout_seconds)
    except PortfolioSeedError:
        raise
    except Exception:
        raise PortfolioSeedError() from None
