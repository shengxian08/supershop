import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from ecommerce_agent.identity.contracts import IdentityError, PendingLoginInput, VerifiedLogin
from ecommerce_agent.infrastructure.database.browser_identity import PostgresBrowserIdentityStore
from ecommerce_agent.infrastructure.database.models import CustomerRow
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.security.actor import ActorContext
from tests.integration.sessions.test_session_store import seed_owner

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ISSUER = "https://identity.example.test"


def digest() -> str:
    return hashlib.sha256(uuid4().bytes).hexdigest()


def pending() -> PendingLoginInput:
    return PendingLoginInput(
        state_hash=digest(),
        binding_hash=digest(),
        code_verifier="a" * 64,
        nonce_hash=digest(),
    )


async def test_pending_is_bound_and_consumed_exactly_once_under_concurrency(
    migrated_postgres_url: str,
) -> None:
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    store = PostgresBrowserIdentityStore(build_session_factory(engine))
    challenge = pending()
    try:
        await store.save_pending(challenge)
        with pytest.raises(IdentityError) as captured:
            await store.consume_pending(challenge.state_hash, digest())
        assert captured.value.code == "INVALID_LOGIN"
        results = await asyncio.gather(
            store.consume_pending(challenge.state_hash, challenge.binding_hash),
            store.consume_pending(challenge.state_hash, challenge.binding_hash),
            return_exceptions=True,
        )
        successes = [item for item in results if not isinstance(item, BaseException)]
        assert len(successes) == 1
        assert successes[0].code_verifier == challenge.code_verifier
        failures = [item for item in results if isinstance(item, IdentityError)]
        assert len(failures) == 1 and failures[0].code == "INVALID_LOGIN"
    finally:
        await engine.dispose()


async def test_expired_pending_is_never_consumed_and_capacity_is_bounded(
    migrated_postgres_url: str,
) -> None:
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    store = PostgresBrowserIdentityStore(factory, max_pending=1)
    first, second = pending(), pending()
    try:
        # Each test owns a disposable database; clear only this new subsystem.
        async with factory.begin() as session:
            await session.execute(text("DELETE FROM browser_login_pending"))
        await store.save_pending(first)
        with pytest.raises(IdentityError) as captured:
            await store.save_pending(second)
        assert captured.value.code == "CAPACITY_EXCEEDED"
        async with factory.begin() as session:
            await session.execute(
                text(
                    "UPDATE browser_login_pending SET created_at=now()-interval '6 minutes', "
                    "expires_at=now()-interval '1 minute' WHERE state_hash=:state"
                ),
                {"state": first.state_hash},
            )
        with pytest.raises(IdentityError):
            await store.consume_pending(first.state_hash, first.binding_hash)
        await store.save_pending(second)
        assert await store.consume_pending(second.state_hash, second.binding_hash)
    finally:
        await engine.dispose()


async def test_browser_session_survives_pool_restart_rotates_and_revokes(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    store = PostgresBrowserIdentityStore(factory)
    login = VerifiedLogin(
        ActorContext(owner.tenant_id, owner.customer_id, owner.subject),
        ISSUER,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    first, csrf = digest(), digest()
    try:
        saved = await store.create_session(login, first, csrf)
        assert saved.actor == login.actor
        assert saved.expires_at <= login.expires_at
        await engine.dispose()
        restored = await PostgresBrowserIdentityStore(factory).get_session(first)
        assert restored == saved
        second = digest()
        await store.create_session(login, second, csrf, replace_session_hash=first)
        with pytest.raises(IdentityError) as captured:
            await store.get_session(first)
        assert captured.value.code == "SESSION_EXPIRED"
        assert (await store.get_session(second)).actor == login.actor
        await store.revoke_session(second)
        await store.revoke_session(second)
        with pytest.raises(IdentityError):
            await store.get_session(second)
    finally:
        await engine.dispose()


async def test_first_verified_login_creates_only_customer_and_immutable_subject_binding(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    store = PostgresBrowserIdentityStore(factory)
    new_customer = uuid4()
    login = VerifiedLogin(
        ActorContext(owner.tenant_id, new_customer, "new-user"),
        ISSUER,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    try:
        await store.create_session(login, digest(), digest())
        async with factory() as session:
            assert await session.get(CustomerRow, (owner.tenant_id, new_customer)) is not None
            assert (
                await session.scalar(
                    text("SELECT count(*) FROM catalog_memberships WHERE tenant_id=:tenant"),
                    {"tenant": owner.tenant_id},
                )
                == 0
            )
        for changed in (
            ActorContext(owner.tenant_id, uuid4(), "new-user"),
            ActorContext(owner.tenant_id, new_customer, "different-user"),
            ActorContext(uuid4(), uuid4(), "unknown-tenant"),
        ):
            with pytest.raises(IdentityError) as captured:
                await store.create_session(
                    VerifiedLogin(changed, ISSUER, login.expires_at),
                    digest(),
                    digest(),
                )
            assert captured.value.code == "IDENTITY_CONFLICT"
        async with factory() as session:
            assert (
                await session.scalar(
                    select(func.count())
                    .select_from(CustomerRow)
                    .where(
                        CustomerRow.tenant_id == owner.tenant_id,
                    )
                )
                == 2
            )
    finally:
        await engine.dispose()


async def test_session_expiry_and_owner_capacity_do_not_revoke_existing_sessions(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    store = PostgresBrowserIdentityStore(factory, max_sessions_per_identity=1)
    login = VerifiedLogin(
        ActorContext(owner.tenant_id, owner.customer_id, owner.subject),
        ISSUER,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    first = digest()
    try:
        await store.create_session(login, first, digest())
        with pytest.raises(IdentityError) as captured:
            await store.create_session(login, digest(), digest())
        assert captured.value.code == "CAPACITY_EXCEEDED"
        assert await store.get_session(first)
        async with factory.begin() as session:
            await session.execute(
                text(
                    "UPDATE browser_sessions SET created_at=now()-interval '2 minutes', "
                    "expires_at=now()-interval '1 minute' WHERE session_hash=:hash"
                ),
                {"hash": first},
            )
        with pytest.raises(IdentityError) as captured:
            await store.get_session(first)
        assert captured.value.code == "SESSION_EXPIRED"
        await store.create_session(login, digest(), digest())
        with pytest.raises(IdentityError):
            await store.create_session(
                VerifiedLogin(login.actor, ISSUER, datetime.now(UTC) - timedelta(seconds=1)),
                digest(),
                digest(),
            )
    finally:
        await engine.dispose()


async def test_failed_session_insert_rolls_back_first_customer_and_subject_binding(
    migrated_postgres_url: str,
) -> None:
    owner = await seed_owner(migrated_postgres_url)
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    factory = build_session_factory(engine)
    store = PostgresBrowserIdentityStore(factory)
    new_customer = uuid4()
    session_hash = digest()
    login = VerifiedLogin(
        ActorContext(owner.tenant_id, new_customer, "failed-login"),
        ISSUER,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    try:
        async with factory.begin() as session:
            await session.execute(
                text(
                    "ALTER TABLE browser_sessions ADD CONSTRAINT test_fail_session "
                    f"CHECK (session_hash <> '{session_hash}')"
                )
            )
        with pytest.raises(IdentityError) as captured:
            await store.create_session(login, session_hash, digest())
        assert captured.value.code == "STORAGE_UNAVAILABLE"
        assert captured.value.__context__ is None
        async with factory() as session:
            assert await session.get(CustomerRow, (owner.tenant_id, new_customer)) is None
            assert (
                await session.scalar(
                    text("SELECT count(*) FROM identity_subject_bindings WHERE tenant_id=:tenant"),
                    {"tenant": owner.tenant_id},
                )
                == 0
            )
    finally:
        async with factory.begin() as session:
            await session.execute(
                text("ALTER TABLE browser_sessions DROP CONSTRAINT test_fail_session")
            )
        await engine.dispose()
