import asyncio
import hashlib
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.identity.contracts import IdentityError, VerifiedLogin
from ecommerce_agent.infrastructure.database.browser_identity import PostgresBrowserIdentityStore
from ecommerce_agent.infrastructure.database.models import BrowserSessionRow
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.security.actor import ActorContext
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ISSUER = "https://capacity.example.test"


def digest() -> str:
    return hashlib.sha256(uuid4().bytes).hexdigest()


def login(actor: ActorContext, issuer: str = ISSUER) -> VerifiedLogin:
    return VerifiedLogin(actor, issuer, datetime.now(UTC) + timedelta(minutes=30))


def error_types(error: BaseException) -> str:
    """Only exception classes and validated SQLSTATEs; never SQL, values, or messages."""
    pending = [error]
    seen: set[int] = set()
    details = []
    while pending and len(seen) < 8:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        detail = type(current).__name__
        sqlstate = getattr(current, "sqlstate", None)
        if isinstance(sqlstate, str) and re.fullmatch(r"[0-9A-Z]{5}", sqlstate):
            detail += " SQLSTATE=" + sqlstate
        if isinstance(current, IdentityError):
            detail += " code=" + current.code
        details.append(detail)
        for candidate in (current.__cause__, current.__context__, getattr(current, "orig", None)):
            if isinstance(candidate, BaseException):
                pending.append(candidate)
    return " -> ".join(details)


@pytest_asyncio.fixture
async def capacity_factory(
    migrated_postgres_url: str,
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    try:
        yield build_session_factory(engine)
    finally:
        await engine.dispose()


async def active_count(
    factory: async_sessionmaker[AsyncSession], actor: ActorContext | None = None,
) -> int:
    query = select(func.count()).select_from(BrowserSessionRow).where(
        BrowserSessionRow.revoked_at.is_(None),
        BrowserSessionRow.expires_at > func.clock_timestamp(),
    )
    if actor is not None:
        query = query.where(
            BrowserSessionRow.tenant_id == actor.tenant_id,
            BrowserSessionRow.actor_subject == actor.subject,
            BrowserSessionRow.issuer == ISSUER,
        )
    async with factory() as session:
        return int((await session.scalar(query)) or 0)


@pytest.mark.parametrize("same_creation_time", [False, True])
async def test_eviction_is_oldest_first_and_scoped_to_full_identity(
    migrated_postgres_url: str, capacity_factory: async_sessionmaker[AsyncSession],
    same_creation_time: bool,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    store = PostgresBrowserIdentityStore(
        capacity_factory, max_sessions_per_identity=2, identity_capacity_policy="evict_oldest",
    )
    first, second, third = digest(), digest(), digest()
    await store.create_session(login(actor), first, digest())
    await store.create_session(login(actor), second, digest())
    other_issuer = digest()
    await store.create_session(login(actor, "https://other.example.test"), other_issuer, digest())
    other_subject = ActorContext(actor.tenant_id, uuid4(), "other-subject")
    other_subject_hash = digest()
    await store.create_session(login(other_subject), other_subject_hash, digest())
    other_tenant_owner = await seed_owner(migrated_postgres_url)
    other_tenant = ActorContext(
        other_tenant_owner.tenant_id, other_tenant_owner.customer_id, actor.subject,
    )
    other_tenant_hash = digest()
    await store.create_session(login(other_tenant), other_tenant_hash, digest())
    async with capacity_factory.begin() as session:
        for handle, minutes in ((first, 2), (second, 2 if same_creation_time else 1)):
            await session.execute(
                text("UPDATE browser_sessions SET created_at=now()-:age * interval '1 minute' "
                     "WHERE session_hash=:hash"), {"age": minutes, "hash": handle},
            )
    evicted = min(first, second) if same_creation_time else first
    retained = second if evicted == first else first
    await store.create_session(login(actor), third, digest())
    with pytest.raises(IdentityError) as captured:
        await store.get_session(evicted)
    assert captured.value.code == "SESSION_EXPIRED"
    for handle in (retained, third, other_issuer, other_subject_hash, other_tenant_hash):
        assert await store.get_session(handle)
    assert await active_count(capacity_factory, actor) == 2


async def test_concurrent_demo_logins_never_exceed_ten_active_sessions(
    migrated_postgres_url: str, capacity_factory: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    store = PostgresBrowserIdentityStore(capacity_factory, identity_capacity_policy="evict_oldest")
    handles = [digest() for _ in range(25)]
    verified = login(actor)
    database_errors: list[str] = []
    original_transaction = store._transaction

    @asynccontextmanager
    async def diagnosed_transaction() -> AsyncIterator[AsyncSession]:
        try:
            async with original_transaction() as session:
                yield session
        except Exception as error:
            database_errors.append(error_types(error))
            raise

    monkeypatch.setattr(store, "_transaction", diagnosed_transaction)
    created = await asyncio.gather(
        *(store.create_session(verified, handle, digest()) for handle in handles),
        return_exceptions=True,
    )
    creation_errors = [error_types(item) for item in created if isinstance(item, BaseException)]
    assert len(creation_errors) == 0, {
        "creation_error_types": creation_errors, "database_error_types": database_errors,
    }
    assert await active_count(capacity_factory, actor) == 10
    sessions = await asyncio.gather(
        *(store.get_session(handle) for handle in handles), return_exceptions=True,
    )
    assert sum(not isinstance(item, BaseException) for item in sessions) == 10
    failures = [item for item in sessions if isinstance(item, IdentityError)]
    assert len(failures) == 15
    assert all(item.code == "SESSION_EXPIRED" for item in failures)


async def test_eviction_stays_bounded_with_analyzed_data_and_alternative_join_plans(
    migrated_postgres_url: str, capacity_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    store = PostgresBrowserIdentityStore(
        capacity_factory, identity_capacity_policy="evict_oldest",
    )
    handles = [digest() for _ in range(10)]
    for handle in handles:
        await store.create_session(login(actor), handle, digest())
    for _ in range(6):
        await store.create_session(login(actor, "https://other.example.test"), digest(), digest())
    # Exercise a populated/analyzed table with alternative join and materialization plans.
    async with capacity_factory.begin() as session:
        await session.execute(text("ANALYZE browser_sessions"))
        await session.execute(text("SET enable_hashjoin=off"))
        await session.execute(text("SET enable_mergejoin=off"))
        await session.execute(text("SET enable_material=off"))
    third = digest()
    await store.create_session(login(actor), third, digest())
    assert await active_count(capacity_factory, actor) == 10
    for handle in handles[1:]:
        assert await store.get_session(handle)
    assert await store.get_session(third)
    with pytest.raises(IdentityError) as captured:
        await store.get_session(handles[0])
    assert captured.value.code == "SESSION_EXPIRED"


@pytest.mark.parametrize("replace_current", [False, True])
async def test_failed_insert_rolls_back_eviction_or_explicit_replacement(
    migrated_postgres_url: str, capacity_factory: async_sessionmaker[AsyncSession],
    replace_current: bool,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    store = PostgresBrowserIdentityStore(
        capacity_factory, max_sessions_per_identity=1, identity_capacity_policy="evict_oldest",
    )
    original, collision = digest(), digest()
    await store.create_session(login(actor), original, digest())
    await store.create_session(login(actor, "https://other.example.test"), collision, digest())
    with pytest.raises(IdentityError) as captured:
        await store.create_session(
            login(actor), collision, digest(),
            replace_session_hash=original if replace_current else None,
        )
    assert captured.value.code == "STORAGE_UNAVAILABLE"
    assert await store.get_session(original)
    assert await store.get_session(collision)
    assert await active_count(capacity_factory, actor) == 1


async def test_eviction_rechecks_global_capacity_and_never_evicts_another_identity(
    migrated_postgres_url: str, capacity_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    total = await active_count(capacity_factory)
    store = PostgresBrowserIdentityStore(
        capacity_factory, max_sessions=total + 1, max_sessions_per_identity=1,
        identity_capacity_policy="evict_oldest",
    )
    first, second = digest(), digest()
    await store.create_session(login(actor), first, digest())
    await store.create_session(login(actor), second, digest())
    assert await store.get_session(second)
    with pytest.raises(IdentityError) as captured:
        await store.create_session(
            login(ActorContext(actor.tenant_id, uuid4(), "another-subject")), digest(), digest(),
        )
    assert captured.value.code == "CAPACITY_EXCEEDED"
    assert await store.get_session(second)
    assert await active_count(capacity_factory) == total + 1


async def test_default_policy_rejects_capacity_without_revoking_existing_session(
    migrated_postgres_url: str, capacity_factory: async_sessionmaker[AsyncSession],
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    actor = ActorContext(owner.tenant_id, owner.customer_id, owner.subject)
    store = PostgresBrowserIdentityStore(capacity_factory, max_sessions_per_identity=1)
    original = digest()
    await store.create_session(login(actor), original, digest())
    with pytest.raises(IdentityError) as captured:
        await store.create_session(login(actor), digest(), digest())
    assert captured.value.code == "CAPACITY_EXCEEDED"
    assert await store.get_session(original)
