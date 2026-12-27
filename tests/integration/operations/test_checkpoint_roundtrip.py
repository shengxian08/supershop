import base64
import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import insert, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer

from ecommerce_agent.demo.fixtures import DEMO_CUSTOMER, DEMO_PRODUCT, DEMO_TENANT_A
from ecommerce_agent.demo.seed import seed_demo_tenant
from ecommerce_agent.infrastructure.database.models import (
    ImageAssetRow,
    ImageBlobAttemptRow,
    OrderItemRow,
    ProductRow,
)
from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.media.assets import AssetError, BlobKey
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError
from ecommerce_agent.operations.checkpoints.postgres import PgTools
from ecommerce_agent.operations.checkpoints.service import backup, release, restore
from ecommerce_agent.operations.checkpoints.service import status as recovery_status

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class ContainerTools(PgTools):
    def __init__(self, url: str, container_id: str) -> None:
        super().__init__(url)
        self._environment.update(PGHOST="127.0.0.1", PGPORT="5432")
        self.container_id = container_id

    def _argv(self, name: str, arguments: list[str]) -> list[str]:
        options = [
            part for key in self._environment if key.startswith("PG") for part in ("--env", key)
        ]
        return ["docker", "exec", "-i", *options, self.container_id, name, *arguments]


@pytest.fixture
def database() -> Iterator[tuple[str, str]]:
    with PostgresContainer(
        "postgres:16-alpine@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685",
        username="checkpoint_test",
        password="checkpoint_test",
        dbname="checkpoint_source",
        driver="asyncpg",
    ) as container:
        url = container.get_connection_url()
        config = Config("alembic.ini")
        config.set_main_option("sqlalchemy.url", url)
        command.upgrade(config, "head")
        yield url, container.get_wrapped_container().id


async def target_database(url: str) -> str:
    name = "restore_" + uuid4().hex[:12]
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
    finally:
        await engine.dispose()
    return make_url(url).set(database=name).render_as_string(hide_password=False)


async def test_encrypted_checkpoint_restores_prices_assets_and_fences_startup(
    database: tuple[str, str], tmp_path: Path
) -> None:
    url, container_id = database
    storage, restored = tmp_path / "private", tmp_path / "restored"
    storage.mkdir()
    engine = create_async_engine(url)
    data = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
    )
    digest = hashlib.sha256(data).hexdigest()
    key, retired = BlobKey(DEMO_TENANT_A, uuid4()), BlobKey(DEMO_TENANT_A, uuid4())
    now = datetime.now(UTC)
    try:
        from ecommerce_agent.commerce.application import CatalogManagementService
        from ecommerce_agent.infrastructure.database.aftersales_models import RefundRow
        from ecommerce_agent.infrastructure.database.models import (
            CatalogMembershipRow,
            CustomerRow,
            TenantRow,
        )
        from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
        from ecommerce_agent.modules.catalog.adapters.sqlalchemy_commands import (
            SqlAlchemyCatalogManagementRepository,
        )
        from tests.integration.commerce.test_aftersales import approved
        from tests.integration.modules.catalog.test_catalog_management import MANAGER

        factory = build_session_factory(engine)
        async with factory.begin() as session:
            session.add(TenantRow(id=MANAGER.tenant_id))
            await session.flush()
            session.add(CustomerRow(tenant_id=MANAGER.tenant_id, id=MANAGER.customer_id))
            await session.flush()
            session.add(
                CatalogMembershipRow(
                    tenant_id=MANAGER.tenant_id,
                    customer_id=MANAGER.customer_id,
                    actor_subject=MANAGER.subject,
                    role="catalog_manager",
                    is_active=True,
                )
            )
        commerce = CatalogManagementService(SqlAlchemyCatalogManagementRepository(factory))
        await approved(factory, commerce)
        from ecommerce_agent.commerce.address_book import AddressChange
        from ecommerce_agent.commerce.purchasing import scope
        from ecommerce_agent.infrastructure.database.address_book import PostgresAddressBook
        from tests.commerce.test_address_book import shipping

        address_books = PostgresAddressBook(factory)
        await address_books.change(
            scope(MANAGER),
            AddressChange(
                client_request_id=uuid4(),
                expected_version=0,
                operation="create",
                shipping=shipping(),
            ),
            uuid4(),
        )
        original_addresses = await address_books.read(scope(MANAGER))
        await seed_demo_tenant(build_session_factory(engine), DEMO_TENANT_A)
        from ecommerce_agent.commerce.cart_proposals import CartProposalInput
        from ecommerce_agent.commerce.purchasing import PurchaseScope
        from ecommerce_agent.infrastructure.database.cart_proposals import (
            PostgresCartProposalRepository,
        )

        cart_owner = PurchaseScope(DEMO_TENANT_A, DEMO_CUSTOMER, "synthetic-customer")
        cart_proposals = PostgresCartProposalRepository(factory)
        applied_cart = await cart_proposals.propose(
            cart_owner, uuid4(), uuid4(), CartProposalInput(product_id=DEMO_PRODUCT, quantity=1),
        )
        applied_cart = await cart_proposals.confirm(
            cart_owner, applied_cart.proposal_id, applied_cart.digest,
        )
        pending_cart = await cart_proposals.propose(
            cart_owner, uuid4(), uuid4(), CartProposalInput(product_id=DEMO_PRODUCT, quantity=2),
        )
        from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
        from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
        from ecommerce_agent.sessions.models import SessionOwner
        from tests.integration.sessions.test_execution_steps import event
        from tests.integration.sessions.test_session_store import command as run_command
        from tests.integration.sessions.test_store_hardening import success

        owner = SessionOwner(DEMO_TENANT_A, DEMO_CUSTOMER, "synthetic-customer")
        sessions = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=300)
        run = (await sessions.begin_run(run_command(owner))).run
        steps = PostgresStepStore(build_session_factory(engine))
        await steps.record(owner, run.run_id, event())
        await steps.record(owner, run.run_id, event(done=True))
        await sessions.finish_run(owner, success(run.run_id, "my question", "saved answer"))
        original_session = await sessions.get_session(owner, run.session_id)
        original_steps = await steps.read(owner, run.run_id)
        store = FileBlobStore(storage)
        await store.put(key, data, digest)
        await store.retire(retired)
        async with engine.begin() as connection:
            for blob, status in ((key, "ready"), (retired, "failed")):
                asset_id = uuid4()
                await connection.execute(
                    insert(ImageAssetRow).values(
                        tenant_id=DEMO_TENANT_A,
                        id=asset_id,
                        customer_id=DEMO_CUSTOMER,
                        actor_subject="customer",
                        client_request_id=uuid4(),
                        request_fingerprint="a" * 64,
                        blob_id=blob.blob_id,
                        status=status,
                        source="upload",
                        media_type="image/png",
                        byte_size=len(data),
                        sha256=digest,
                        width=1,
                        height=1,
                        created_at=now,
                        ready_at=now if status == "ready" else None,
                    )
                )
                await connection.execute(
                    insert(ImageBlobAttemptRow).values(
                        tenant_id=DEMO_TENANT_A,
                        blob_id=blob.blob_id,
                        asset_id=asset_id,
                        byte_size=len(data),
                        created_at=now,
                        deleted_at=now if status == "failed" else None,
                    )
                )
        bundle = tmp_path / "snapshot.ecbk"
        snapshot = await backup(
            url,
            storage,
            bundle,
            b"k" * 32,
            tools=ContainerTools(url, container_id),
            maintenance=True,
        )
        assert b"checkpoint_test" not in bundle.read_bytes()
        assert b"PRIVATE_STREET" not in bundle.read_bytes()
        await address_books.change(
            scope(MANAGER),
            AddressChange(
                client_request_id=uuid4(),
                expected_version=1,
                operation="delete",
                address_id=original_addresses.items[0].address_id,
            ),
            uuid4(),
        )
        # Later source changes must never affect the restored checkpoint.
        async with engine.begin() as connection:
            await connection.execute(update(ProductRow).values(price_minor=39900))
        with pytest.raises(CheckpointError, match="CHECKPOINT_TARGET_NOT_EMPTY"):
            await restore(
                url,
                bundle,
                tmp_path / "must_not_exist",
                b"k" * 32,
                tools=ContainerTools(url, container_id),
            )
        assert not (tmp_path / "must_not_exist").exists()
        target = await target_database(url)
        with pytest.raises(CheckpointError):
            await restore(
                target, bundle, restored, b"z" * 32, tools=ContainerTools(target, container_id)
            )
        untouched = create_async_engine(target)
        try:
            async with untouched.connect() as connection:
                assert (
                    await connection.scalar(
                        text("SELECT count(*) FROM pg_tables WHERE schemaname='public'")
                    )
                    == 0
                )
        finally:
            await untouched.dispose()
        result = await restore(
            target, bundle, restored, b"k" * 32, tools=ContainerTools(target, container_id)
        )
        assert result.checkpoint_id == snapshot.checkpoint_id and result.state == "validated"
        target_engine = create_async_engine(target)
        try:
            assert (
                await PostgresAddressBook(build_session_factory(target_engine)).read(scope(MANAGER))
                == original_addresses
            )
            with pytest.raises(CheckpointError, match="RECOVERY_REVIEW_REQUIRED"):
                await ensure_recovery_released(target_engine)
            async with target_engine.connect() as connection:
                assert (
                    await connection.scalar(
                        select(ProductRow.price_minor).where(
                            ProductRow.id == DEMO_PRODUCT, ProductRow.tenant_id == DEMO_TENANT_A
                        )
                    )
                    == 29900
                )
                assert (
                    await connection.scalar(
                        select(OrderItemRow.unit_price_minor).where(
                            OrderItemRow.tenant_id == DEMO_TENANT_A
                        )
                    )
                    == 25900
                )
                assert await connection.scalar(select(PaymentRow.state)) == "paid"
                assert await connection.scalar(select(RefundRow.state)) == "queued"
            recovered_sessions = PostgresSessionStore(
                build_session_factory(target_engine), run_timeout_seconds=300
            )
            assert await recovered_sessions.get_session(owner, run.session_id) == original_session
            assert (
                await PostgresStepStore(build_session_factory(target_engine)).read(
                    owner, run.run_id
                )
                == original_steps
            )
            assert await FileBlobStore(restored).get(key, len(data), digest) == data
            with pytest.raises(AssetError):
                await FileBlobStore(restored).put(retired, data, digest)
            await release(
                target,
                restored,
                snapshot.checkpoint_id,
                "Synthetic drill reviewed; no external actions need replay.",
            )
            await ensure_recovery_released(target_engine)
            restored_cart_proposals = PostgresCartProposalRepository(
                build_session_factory(target_engine),
            )
            assert await restored_cart_proposals.confirm(
                cart_owner, applied_cart.proposal_id, applied_cart.digest,
            ) == applied_cart
            rejected_cart = await restored_cart_proposals.confirm(
                cart_owner, pending_cart.proposal_id, pending_cart.digest,
            )
            assert rejected_cart.status == "rejected" and rejected_cart.result is None
            from ecommerce_agent.infrastructure.database.purchasing import (
                PostgresPurchasingRepository,
            )

            recovered_cart = await PostgresPurchasingRepository(
                build_session_factory(target_engine),
            ).cart(cart_owner)
            assert recovered_cart.version == 1 and recovered_cart.items[0].quantity == 1
            async with target_engine.connect() as connection:
                assert await connection.scalar(select(PaymentRow.state)) == "paid"
                assert await connection.scalar(select(RefundRow.state)) == "review"
        finally:
            await target_engine.dispose()
        # A failed pg_restore leaves the committed guard and cannot expose an empty target.
        failed_target = await target_database(url)

        class FailingTools(ContainerTools):
            def restore(self, source: Path) -> None:
                raise CheckpointError("CHECKPOINT_DATABASE_COMMAND")

        with pytest.raises(CheckpointError, match="CHECKPOINT_DATABASE_COMMAND"):
            await restore(
                failed_target,
                bundle,
                tmp_path / "failed-assets",
                b"k" * 32,
                tools=FailingTools(failed_target, container_id),
            )
        failed = await recovery_status(failed_target)
        assert failed and failed.state == "restoring"
        assert not (tmp_path / "failed-assets").exists()
    finally:
        await engine.dispose()
