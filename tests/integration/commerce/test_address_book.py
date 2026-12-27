import asyncio
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from ecommerce_agent.commerce.address_book import AddressChange, AddressError
from ecommerce_agent.commerce.purchasing import PurchaseScope
from ecommerce_agent.infrastructure.database.address_book import PostgresAddressBook
from ecommerce_agent.infrastructure.database.address_book_models import (
    AddressBookRow,
    AddressReceiptRow,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from tests.commerce.test_address_book import shipping
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def setup(
    url: str,
) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession], PostgresAddressBook, PurchaseScope]:
    owner = await seed_owner(url)
    engine = create_async_engine(url)
    factory = build_session_factory(engine)
    return (
        engine,
        factory,
        PostgresAddressBook(factory),
        PurchaseScope(owner.tenant_id, owner.customer_id, owner.subject),
    )


async def test_crud_default_replay_and_receipt_contains_no_address(
    migrated_postgres_url: str,
) -> None:
    engine, factory, repo, owner = await setup(migrated_postgres_url)
    try:
        assert (await repo.read(owner)).version == 0
        create = AddressChange(
            client_request_id=uuid4(),
            expected_version=0,
            operation="create",
            shipping=shipping(),
            label="家",
        )
        first = await repo.change(owner, create, uuid4())
        assert await repo.change(owner, create, uuid4()) == first
        assert await repo.receipt(owner, create.client_request_id) == first
        book = await repo.read(owner)
        assert book.version == 1 and book.items[0].shipping == shipping()
        assert book.default_address_id is None
        await repo.change(
            owner,
            AddressChange(
                client_request_id=uuid4(),
                expected_version=1,
                operation="default",
                address_id=first.address_id,
            ),
            uuid4(),
        )
        assert (await repo.read(owner)).default_address_id == first.address_id
        updated = shipping().model_copy(update={"address_line": "PRIVATE_UPDATED"})
        await repo.change(
            owner,
            AddressChange(
                client_request_id=uuid4(),
                expected_version=2,
                operation="update",
                address_id=first.address_id,
                shipping=updated,
                label="公司",
            ),
            uuid4(),
        )
        delete = AddressChange(
            client_request_id=uuid4(),
            expected_version=3,
            operation="delete",
            address_id=first.address_id,
        )
        receipt = await repo.change(owner, delete, uuid4())
        assert await repo.change(owner, delete, uuid4()) == receipt
        assert await repo.change(owner, create, uuid4()) == first
        book = await repo.read(owner)
        assert book.version == 4 and not book.items and book.default_address_id is None
        async with factory() as session:
            rows = (
                (
                    await session.execute(
                        text(
                            "SELECT row_to_json(r)::text FROM customer_address_receipts r "
                            "WHERE tenant_id=:tenant"
                        ),
                        {"tenant": owner.tenant_id},
                    )
                )
                .scalars()
                .all()
            )
            assert len(rows) == 4 and all(
                "PRIVATE" not in value and "13800000000" not in value for value in rows
            )
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AddressBookRow)
                    .where(AddressBookRow.tenant_id == owner.tenant_id)
                )
                == 1
            )
    finally:
        await engine.dispose()


async def test_revision_race_and_changed_idempotency_content(migrated_postgres_url: str) -> None:
    engine, factory, repo, owner = await setup(migrated_postgres_url)
    try:
        commands = [
            AddressChange(
                client_request_id=uuid4(),
                expected_version=0,
                operation="create",
                shipping=shipping(),
            )
            for _ in range(2)
        ]
        results = await asyncio.gather(
            *(repo.change(owner, command, uuid4()) for command in commands), return_exceptions=True
        )
        assert sum(not isinstance(item, Exception) for item in results) == 1
        assert [item.code for item in results if isinstance(item, AddressError)] == [
            "ADDRESS_BOOK_CHANGED"
        ]
        winner = next(
            command
            for command, result in zip(commands, results, strict=True)
            if not isinstance(result, Exception)
        )
        with pytest.raises(AddressError, match="ADDRESS_REQUEST_CONFLICT"):
            await repo.change(owner, winner.model_copy(update={"label": "changed"}), uuid4())
        assert (await repo.read(owner)).version == 1
        async with factory() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(AddressReceiptRow)
                    .where(AddressReceiptRow.tenant_id == owner.tenant_id)
                )
                == 1
            )
    finally:
        await engine.dispose()


async def test_full_identity_isolation_and_no_customer(migrated_postgres_url: str) -> None:
    engine, _, repo, owner = await setup(migrated_postgres_url)
    other = await seed_owner(migrated_postgres_url)
    try:
        sibling = uuid4()
        async with engine.begin() as connection:
            await connection.execute(
                text("INSERT INTO customers(tenant_id,id) VALUES (:tenant,:id)"),
                {"tenant": owner.tenant_id, "id": sibling},
            )
            await connection.execute(
                text("INSERT INTO customers(tenant_id,id) VALUES (:tenant,:id)"),
                {"tenant": other.tenant_id, "id": owner.customer_id},
            )
        receipt = await repo.change(
            owner,
            AddressChange(
                client_request_id=uuid4(),
                expected_version=0,
                operation="create",
                shipping=shipping(),
            ),
            uuid4(),
        )
        for who in [
            PurchaseScope(other.tenant_id, other.customer_id, other.subject),
            PurchaseScope(owner.tenant_id, sibling, owner.subject),
            PurchaseScope(other.tenant_id, owner.customer_id, owner.subject),
            PurchaseScope(owner.tenant_id, owner.customer_id, "different-subject"),
        ]:
            assert not (await repo.read(who)).items
            with pytest.raises(AddressError, match="ADDRESS_NOT_FOUND"):
                await repo.receipt(who, receipt.client_request_id)
            with pytest.raises(AddressError, match="ADDRESS_NOT_FOUND"):
                await repo.change(
                    who,
                    AddressChange(
                        client_request_id=uuid4(),
                        expected_version=0,
                        operation="delete",
                        address_id=receipt.address_id,
                    ),
                    uuid4(),
                )
        with pytest.raises(AddressError, match="ADDRESS_FORBIDDEN"):
            await repo.read(PurchaseScope(owner.tenant_id, uuid4(), owner.subject))
    finally:
        await engine.dispose()


async def test_capacity_allows_edit_delete_and_same_request_replay(
    migrated_postgres_url: str,
) -> None:
    engine, _, repo, owner = await setup(migrated_postgres_url)
    try:
        last = None
        maximum = shipping().model_copy(
            update={
                "recipient": "😀" * 80,
                "phone": "😀" * 40,
                "region": "😀" * 120,
                "city": "😀" * 120,
                "address_line": "😀" * 300,
                "postal_code": "😀" * 32,
            }
        )
        for version in range(20):
            last = AddressChange(
                client_request_id=uuid4(),
                expected_version=version,
                operation="create",
                shipping=maximum,
                label="😀" * 40,
            )
            await repo.change(owner, last, uuid4())
        assert last is not None
        assert (await repo.change(owner, last, uuid4())).version == 20
        with pytest.raises(AddressError, match="ADDRESS_CAPACITY"):
            await repo.change(
                owner,
                last.model_copy(update={"client_request_id": uuid4(), "expected_version": 20}),
                uuid4(),
            )
        item = (await repo.read(owner)).items[0]
        await repo.change(
            owner,
            AddressChange(
                client_request_id=uuid4(),
                expected_version=20,
                operation="update",
                address_id=item.address_id,
                shipping=shipping(),
                label="updated",
            ),
            uuid4(),
        )
        await repo.change(
            owner,
            AddressChange(
                client_request_id=uuid4(),
                expected_version=21,
                operation="delete",
                address_id=item.address_id,
            ),
            uuid4(),
        )
        assert len((await repo.read(owner)).items) == 19
    finally:
        await engine.dispose()


async def test_receipt_insert_failure_rolls_back_address_data(migrated_postgres_url: str) -> None:
    engine, _, repo, owner = await setup(migrated_postgres_url)
    name = "fail_address_" + uuid4().hex[:12]
    try:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                f"CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$ "
                "BEGIN RAISE EXCEPTION 'SYNTHETIC_RECEIPT_FAILURE'; END $$"
            )
            await connection.exec_driver_sql(
                f"CREATE TRIGGER {name} BEFORE INSERT ON customer_address_receipts "
                f"FOR EACH ROW EXECUTE FUNCTION {name}()"
            )
        command = AddressChange(
            client_request_id=uuid4(), expected_version=0, operation="create", shipping=shipping()
        )
        with pytest.raises(AddressError, match="ADDRESS_STORAGE_UNAVAILABLE"):
            await repo.change(owner, command, uuid4())
        assert (await repo.read(owner)).version == 0
        with pytest.raises(AddressError, match="ADDRESS_NOT_FOUND"):
            await repo.receipt(owner, command.client_request_id)
    finally:
        async with engine.begin() as connection:
            await connection.exec_driver_sql(
                f"DROP TRIGGER IF EXISTS {name} ON customer_address_receipts"
            )
            await connection.exec_driver_sql(f"DROP FUNCTION IF EXISTS {name}()")
        await engine.dispose()
