import asyncio
from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.contracts import CatalogManagementError, CatalogMutationResult
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.modules.catalog.adapters.sqlalchemy_repository import (
    SqlAlchemyCatalogQueryRepository,
)
from ecommerce_agent.security.actor import ActorContext

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
TENANT = UUID(int=8001)
OTHER_TENANT = UUID(int=8002)
CUSTOMER = UUID(int=8101)
EDITOR_CUSTOMER = UUID(int=8102)
MANAGER = ActorContext(TENANT, CUSTOMER, "merchant")
EDITOR = ActorContext(TENANT, EDITOR_CUSTOMER, "editor")
FOREIGN = ActorContext(OTHER_TENANT, CUSTOMER, "merchant")


@pytest_asyncio.fixture
async def factory(migrated_postgres_url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    from ecommerce_agent.infrastructure.database.models import (
        CatalogMembershipRow,
        CustomerRow,
        TenantRow,
    )

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    async with factory.begin() as session:
        await session.execute(text("TRUNCATE tenants CASCADE"))
        session.add_all([TenantRow(id=TENANT), TenantRow(id=OTHER_TENANT)])
        await session.flush()
        session.add_all(
            [
                CustomerRow(tenant_id=TENANT, id=CUSTOMER),
                CustomerRow(tenant_id=TENANT, id=EDITOR_CUSTOMER),
                CustomerRow(tenant_id=OTHER_TENANT, id=CUSTOMER),
            ]
        )
        await session.flush()
        session.add_all(
            [
                CatalogMembershipRow(
                    tenant_id=actor.tenant_id,
                    customer_id=actor.customer_id,
                    actor_subject=actor.subject,
                    role=role,
                    is_active=True,
                )
                for actor, role in [
                    (MANAGER, "catalog_manager"),
                    (EDITOR, "catalog_editor"),
                    (FOREIGN, "catalog_manager"),
                ]
            ]
        )
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.fixture
def service(factory: async_sessionmaker[AsyncSession]) -> CatalogManagementService:
    from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
        SqlAlchemyCatalogManagementRepository,
    )

    return CatalogManagementService(SqlAlchemyCatalogManagementRepository(factory))


async def create(
    service: CatalogManagementService,
    *,
    sku: str = "SKU-1",
    actor: ActorContext = MANAGER,
    request_id: UUID | None = None,
) -> CatalogMutationResult:
    return await service.create(
        actor=actor,
        client_request_id=request_id or uuid4(),
        trace_id=uuid4(),
        sku=sku,
        name="Initial",
        description="Description",
        price_minor=100,
        currency="CNY",
    )


async def test_specifications_remain_draft_until_publish_and_replay_is_exact(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow

    old = {
        "product_type": "headphones",
        "weight_g": 260,
        "battery_hours": 40,
        "source": "synthetic demo specifications",
    }
    new = {
        **old,
        "weight_g": 240,
        "battery_hours": 50,
        "material": "铝合金",
        "dimensions": "18 x 17 x 8 cm",
    }
    created = await create(service)
    product_id = created.product.product_id
    async with factory.begin() as session:
        row = await session.get(ProductRow, (TENANT, product_id))
        assert row is not None
        row.specifications = old
    published = await service.publish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product_id,
        expected_version=1,
    )
    request_id = uuid4()
    trace_id = uuid4()

    async def update_specifications(specifications: dict[str, object]) -> CatalogMutationResult:
        return await service.update(
            actor=MANAGER,
            client_request_id=request_id,
            trace_id=trace_id,
            product_id=product_id,
            expected_version=published.product.version,
            name="Changed",
            description="Description",
            price_minor=100,
            currency="CNY",
            specifications=specifications,
        )

    changed = await update_specifications(new)
    assert changed.product.specifications == new
    query = SqlAlchemyCatalogQueryRepository(factory)
    current = await query.get_product_detail(TENANT, product_id)
    assert current is not None and current.specifications.weight_g == 260
    replay = await update_specifications(new)
    assert replay.replayed and replay.product == changed.product
    with pytest.raises(CatalogManagementError, match="different catalog input"):
        await update_specifications({**new, "weight_g": 230})
    final = await service.publish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product_id,
        expected_version=changed.product.version,
    )
    current = await query.get_product_detail(TENANT, product_id)
    assert current is not None and current.specifications.weight_g == 240
    assert (
        current.specifications.battery_hours == 50 and current.specifications.material == "铝合金"
    )
    assert not final.product.has_unpublished_changes
    audit = await service.list_audit(actor=MANAGER, product_id=product_id, limit=20)
    assert audit.items[0].after.specifications == new


async def test_omitted_specifications_preserve_published_facts_for_legacy_drafts(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow

    original = {
        "product_type": "vase",
        "material": "陶瓷",
        "weight_g": 620,
        "source": "synthetic demo specifications",
    }
    created = await create(service)
    product_id = created.product.product_id
    async with factory.begin() as session:
        row = await session.get(ProductRow, (TENANT, product_id))
        assert row is not None
        row.specifications = original
    observed = await service.get_product(actor=MANAGER, product_id=product_id)
    assert observed.specifications == original
    changed = await edit(service, created)
    assert changed.product.specifications == original
    await service.publish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product_id,
        expected_version=changed.product.version,
    )
    current = await SqlAlchemyCatalogQueryRepository(factory).get_product_detail(TENANT, product_id)
    assert current is not None and current.specifications.material == "陶瓷"


async def edit(
    service: CatalogManagementService,
    result: CatalogMutationResult,
    *,
    request_id: UUID | None = None,
    actor: ActorContext = MANAGER,
) -> CatalogMutationResult:
    return await service.update(
        actor=actor,
        client_request_id=request_id or uuid4(),
        trace_id=uuid4(),
        product_id=result.product.product_id,
        expected_version=result.product.version,
        name="Changed",
        description="Changed description",
        price_minor=200,
        currency="CNY",
    )


async def test_access_reports_only_current_exact_membership(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow

    assert (await service.access(actor=MANAGER)).role == "catalog_manager"
    assert (await service.access(actor=EDITOR)).role == "catalog_editor"
    for actor in (
        ActorContext(TENANT, CUSTOMER, "other-subject"),
        ActorContext(TENANT, EDITOR_CUSTOMER, "merchant"),
        ActorContext(OTHER_TENANT, EDITOR_CUSTOMER, "editor"),
        ActorContext(TENANT, CUSTOMER, None),
    ):
        assert (await service.access(actor=actor)).role is None
    async with factory.begin() as session:
        await session.execute(update(CatalogMembershipRow).where(
            CatalogMembershipRow.tenant_id == TENANT,
            CatalogMembershipRow.actor_subject == "merchant",
        ).values(is_active=False))
    assert (await service.access(actor=MANAGER)).role is None
    with pytest.raises(CatalogManagementError) as error:
        await create(service)
    assert error.value.code == "FORBIDDEN"


async def test_working_draft_preserves_published_content_until_publish(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    query = SqlAlchemyCatalogQueryRepository(factory)
    created = await create(service, actor=EDITOR)
    product_id = created.product.product_id
    assert created.product.status == "draft"
    assert created.product.has_unpublished_changes
    assert await query.get_product_detail(TENANT, product_id) is None
    published = await service.publish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product_id,
        expected_version=1,
    )
    assert published.product.status == "active"
    assert published.product.published_revision == 1
    assert not published.product.has_unpublished_changes
    edited = await edit(service, published, actor=EDITOR)
    visible = await query.get_product_detail(TENANT, product_id)
    assert visible is not None and visible.name == "Initial" and visible.price_minor == 100
    assert edited.product.name == "Changed" and edited.product.status == "active"
    assert edited.product.has_unpublished_changes
    assert edited.product.draft_revision == 2
    republished = await service.publish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product_id,
        expected_version=edited.product.version,
    )
    visible = await query.get_product_detail(TENANT, product_id)
    assert visible is not None and visible.name == "Changed" and visible.price_minor == 200
    assert not republished.product.has_unpublished_changes
    unpublished = await service.unpublish(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product_id,
        expected_version=republished.product.version,
    )
    assert unpublished.product.status == "draft"
    assert await query.get_product_detail(TENANT, product_id) is None
    archived = await service.archive(
        actor=MANAGER,
        client_request_id=uuid4(),
        trace_id=uuid4(),
        product_id=product_id,
        expected_version=unpublished.product.version,
    )
    assert archived.product.status == "archived" and archived.product.archived_at is not None
    with pytest.raises(CatalogManagementError, match="current state"):
        await edit(service, archived)
    with pytest.raises(CatalogManagementError, match="current state"):
        await service.publish(
            actor=MANAGER,
            client_request_id=uuid4(),
            trace_id=uuid4(),
            product_id=product_id,
            expected_version=archived.product.version,
        )
    events = await service.list_audit(actor=EDITOR, product_id=product_id)
    assert [event.operation for event in events.items] == [
        "archive",
        "unpublish",
        "publish",
        "update",
        "publish",
        "create",
    ]
    assert events.items[-1].before is None
    assert events.items[2].before is not None
    assert events.items[2].after.version == 4


async def test_category_stays_published_until_next_publish_and_legacy_snapshots_load(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import (
        CatalogCommandReceiptRow,
        ProductAuditEventRow,
        ProductDraftRow,
        ProductRow,
    )

    request_id = uuid4()
    created = await service.create(
        actor=MANAGER, client_request_id=request_id, trace_id=uuid4(),
        sku="CATEGORY", name="Home", description="Description", price_minor=100,
        currency="CNY", category="home",
    )
    product_id = created.product.product_id
    assert created.product.category == "home"
    published = await service.publish(
        actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(),
        product_id=product_id, expected_version=1,
    )
    edited = await service.update(
        actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(),
        product_id=product_id, expected_version=published.product.version,
        name="Daily", description="Description", price_minor=100,
        currency="CNY", category="daily",
    )
    async with factory() as session:
        product = await session.get(ProductRow, (TENANT, product_id))
        draft = await session.get(ProductDraftRow, (TENANT, product_id))
        assert product is not None and product.category == "home"
        assert draft is not None and draft.category == "daily"
    assert edited.product.category == "daily"
    republished = await service.publish(
        actor=MANAGER, client_request_id=uuid4(), trace_id=uuid4(),
        product_id=product_id, expected_version=edited.product.version,
    )
    async with factory() as session:
        product = await session.get(ProductRow, (TENANT, product_id))
        assert product is not None and product.category == "daily"
    assert republished.product.category == "daily"

    legacy_request_id = uuid4()
    legacy = await create(service, sku="LEGACY-CATEGORY", request_id=legacy_request_id)
    async with factory.begin() as session:
        receipt = await session.get(
            CatalogCommandReceiptRow, (TENANT, CUSTOMER, "merchant", legacy_request_id)
        )
        assert receipt is not None
        receipt.result_snapshot = {
            key: value for key, value in receipt.result_snapshot.items() if key != "category"
        }
        audit = await session.scalar(select(ProductAuditEventRow).where(
            ProductAuditEventRow.product_id == legacy.product.product_id
        ))
        assert audit is not None
        audit.after_snapshot = {
            key: value for key, value in audit.after_snapshot.items() if key != "category"
        }
    replay = await create(service, sku="LEGACY-CATEGORY", request_id=legacy_request_id)
    assert replay.replayed and replay.product.category == "other"
    events = await service.list_audit(actor=MANAGER, product_id=legacy.product.product_id)
    assert events.items[0].after.category == "other"


async def test_replay_is_stable_after_later_edit_and_conflicts_on_new_content(
    service: CatalogManagementService,
) -> None:
    request_id = uuid4()
    created = await create(service, request_id=request_id)
    await edit(service, created)
    replay = await create(service, request_id=request_id)
    assert replay.replayed and replay.product == created.product
    with pytest.raises(CatalogManagementError) as captured:
        await create(service, sku="OTHER", request_id=request_id)
    assert captured.value.code == "IDEMPOTENCY_CONFLICT"
    events = await service.list_audit(actor=MANAGER, product_id=created.product.product_id)
    assert len(events.items) == 2


async def test_duplicate_requests_and_optimistic_edits_are_concurrency_safe(
    service: CatalogManagementService,
) -> None:
    request_id = uuid4()
    first, second = await asyncio.gather(
        create(service, request_id=request_id), create(service, request_id=request_id)
    )
    assert first.product == second.product
    assert {first.replayed, second.replayed} == {False, True}
    results = await asyncio.gather(
        edit(service, first), edit(service, first), return_exceptions=True
    )
    assert sum(isinstance(item, CatalogMutationResult) for item in results) == 1
    errors = [item for item in results if isinstance(item, CatalogManagementError)]
    assert [error.code for error in errors] == ["PRODUCT_VERSION_CONFLICT"]
    events = await service.list_audit(actor=MANAGER, product_id=first.product.product_id)
    assert len(events.items) == 2


async def test_current_grant_is_required_before_idempotent_replay(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow

    request_id = uuid4()
    await create(service, request_id=request_id)
    async with factory.begin() as session:
        await session.execute(
            update(CatalogMembershipRow)
            .where(
                CatalogMembershipRow.tenant_id == TENANT,
                CatalogMembershipRow.actor_subject == MANAGER.subject,
            )
            .values(is_active=False)
        )
    with pytest.raises(CatalogManagementError) as captured:
        await create(service, request_id=request_id)
    assert captured.value.code == "FORBIDDEN"


@pytest.mark.parametrize(
    "actor",
    [
        ActorContext(TENANT, UUID(int=8999), "merchant"),
        ActorContext(TENANT, CUSTOMER, "different-subject"),
        ActorContext(OTHER_TENANT, EDITOR_CUSTOMER, "merchant"),
        ActorContext(TENANT, CUSTOMER),
    ],
)
async def test_grant_requires_exact_tenant_customer_subject(
    service: CatalogManagementService,
    actor: ActorContext,
) -> None:
    with pytest.raises(CatalogManagementError) as captured:
        await create(service, actor=actor)
    assert captured.value.code == "FORBIDDEN"
    with pytest.raises(CatalogManagementError) as captured:
        await service.list_products(actor=actor)
    assert captured.value.code == "FORBIDDEN"


async def test_editor_cannot_publish_or_archive_and_foreign_product_is_not_found(
    service: CatalogManagementService,
) -> None:
    created = await create(service)
    for operation in (service.publish, service.unpublish, service.archive):
        with pytest.raises(CatalogManagementError) as captured:
            await operation(
                actor=EDITOR,
                client_request_id=uuid4(),
                trace_id=uuid4(),
                product_id=created.product.product_id,
                expected_version=1,
            )
        assert captured.value.code == "FORBIDDEN"
    for product_id in (created.product.product_id, uuid4()):
        with pytest.raises(CatalogManagementError) as captured:
            await service.get_product(actor=FOREIGN, product_id=product_id)
        assert captured.value.code == "PRODUCT_NOT_FOUND"
        with pytest.raises(CatalogManagementError) as captured:
            await service.list_audit(actor=FOREIGN, product_id=product_id)
        assert captured.value.code == "PRODUCT_NOT_FOUND"
    with pytest.raises(CatalogManagementError) as captured:
        await edit(service, created, actor=FOREIGN)
    assert captured.value.code == "PRODUCT_NOT_FOUND"
    foreign = await create(service, actor=FOREIGN)
    assert foreign.product.product_id != created.product.product_id


async def test_duplicate_sku_rolls_back_receipt_and_audit(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import (
        CatalogCommandReceiptRow,
        ProductAuditEventRow,
    )

    await create(service)
    request_id = uuid4()
    with pytest.raises(CatalogManagementError) as captured:
        await create(service, request_id=request_id)
    assert captured.value.code == "PRODUCT_SKU_CONFLICT"
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(CatalogCommandReceiptRow)) == 1
        assert await session.scalar(select(func.count()).select_from(ProductAuditEventRow)) == 1
    corrected = await create(service, sku="CORRECTED", request_id=request_id)
    assert not corrected.replayed


async def test_management_pages_are_bounded_and_include_drafts(
    service: CatalogManagementService,
) -> None:
    created = await create(service, sku="A")
    edited = await edit(service, created)
    await edit(service, edited)
    await create(service, sku="B")
    await create(service, actor=FOREIGN)
    first = await service.list_products(actor=EDITOR, limit=1)
    assert first.has_more and first.next_cursor and first.items[0].sku == "A"
    second = await service.list_products(actor=EDITOR, limit=1, cursor=first.next_cursor)
    assert not second.has_more and second.items[0].sku == "B"
    page = await service.list_audit(actor=EDITOR, product_id=created.product.product_id, limit=2)
    assert page.has_more and page.next_cursor
    assert [event.version for event in page.items] == [3, 2]
    with pytest.raises(CatalogManagementError) as captured:
        await service.list_products(actor=MANAGER, limit=51)
    assert captured.value.code == "INVALID_CATALOG_INPUT"


async def test_late_receipt_failure_rolls_back_product_draft_audit_and_request(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import (
        CatalogCommandReceiptRow,
        ProductAuditEventRow,
    )

    created = await create(service)
    request_id = uuid4()
    # Fail at the receipt insert, after the product and draft UPDATE have been
    # flushed. The audit and receipt share the same final transaction boundary.
    async with factory.begin() as session:
        await session.execute(
            text(
                "ALTER TABLE catalog_command_receipts ADD CONSTRAINT test_fail_late_receipt "
                f"CHECK (client_request_id <> '{request_id}'::uuid)"
            )
        )
    try:
        with pytest.raises(CatalogManagementError) as captured:
            await edit(service, created, request_id=request_id)
        assert captured.value.code == "CATALOG_STORAGE_UNAVAILABLE"
        assert captured.value.__context__ is None
        assert (
            await service.get_product(
                actor=MANAGER,
                product_id=created.product.product_id,
            )
            == created.product
        )
        async with factory() as session:
            assert await session.scalar(select(func.count()).select_from(ProductAuditEventRow)) == 1
            assert (
                await session.scalar(select(func.count()).select_from(CatalogCommandReceiptRow))
                == 1
            )
    finally:
        async with factory.begin() as session:
            await session.execute(
                text("ALTER TABLE catalog_command_receipts DROP CONSTRAINT test_fail_late_receipt")
            )
    # A rolled-back key remains usable; no phantom successful receipt survives.
    corrected = await edit(service, created, request_id=request_id)
    assert corrected.product.version == 2 and not corrected.replayed


async def test_revocation_waits_for_authorized_transaction_then_blocks_future_access(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.catalog_access import change_catalog_access
    from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
        SqlAlchemyCatalogManagementRepository,
    )
    from ecommerce_agent.modules.catalog.management import CatalogScope

    authorized, release = asyncio.Event(), asyncio.Event()

    class PausedRepository(SqlAlchemyCatalogManagementRepository):
        async def _authorize(
            self,
            session: AsyncSession,
            scope: CatalogScope,
            *,
            manager: bool = False,
        ) -> None:
            await super()._authorize(session, scope, manager=manager)
            authorized.set()
            await release.wait()

    service = CatalogManagementService(PausedRepository(factory))
    request_id = uuid4()
    pending = asyncio.create_task(create(service, request_id=request_id))
    revoking: asyncio.Task[bool] | None = None
    try:
        await asyncio.wait_for(authorized.wait(), timeout=2)
        revoking = asyncio.create_task(
            change_catalog_access(
                factory,
                tenant_id=TENANT,
                customer_id=CUSTOMER,
                actor_subject="merchant",
                role=None,
                is_active=False,
                reason="concurrent revocation",
            )
        )
        # PostgreSQL must serialize revocation after the in-flight grant lock;
        # a bounded timeout checks it cannot finish while authorization is held.
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(revoking), timeout=0.1)
        release.set()
        completed = await asyncio.wait_for(pending, timeout=2)
        assert completed.product.version == 1
        assert await asyncio.wait_for(revoking, timeout=2)
        with pytest.raises(CatalogManagementError) as captured:
            await create(service, request_id=request_id)
        assert captured.value.code == "FORBIDDEN"
    finally:
        release.set()
        for task in (pending, revoking):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(t for t in (pending, revoking) if t is not None), return_exceptions=True
        )


async def test_keyset_pages_do_not_strand_large_catalog_or_timestamp_ties(
    service: CatalogManagementService,
    factory: async_sessionmaker[AsyncSession],
) -> None:
    from ecommerce_agent.infrastructure.database.models import ProductRow

    # Legacy/imported rows share a transaction timestamp and have no draft row.
    # More than 1,000 records catches an old bounded-offset dead end.
    ids = {uuid4() for _ in range(1001)}
    async with factory.begin() as session:
        session.add_all(
            [
                ProductRow(
                    tenant_id=TENANT,
                    id=product_id,
                    sku=str(product_id),
                    name="Imported",
                    description="Legacy",
                    price_minor=100,
                    currency="CNY",
                    is_active=True,
                )
                for product_id in ids
            ]
        )
    seen: list[UUID] = []
    cursor: str | None = None
    for _ in range(21):
        page = await service.list_products(actor=MANAGER, limit=50, cursor=cursor)
        seen.extend(product.product_id for product in page.items)
        assert all(product.published_revision == 1 for product in page.items)
        cursor = page.next_cursor
        if not page.has_more:
            break
    assert cursor is None
    assert len(seen) == len(set(seen)) == 1001
    assert set(seen) == ids
