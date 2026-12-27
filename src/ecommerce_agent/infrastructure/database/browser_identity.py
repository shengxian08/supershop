"""Short PostgreSQL transactions for one-use login and revocable browser identity."""

from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, Literal, cast

from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.identity.contracts import (
    BrowserSession,
    IdentityError,
    IdentityErrorCode,
    PendingLogin,
    PendingLoginInput,
    VerifiedLogin,
    require_digest,
)
from ecommerce_agent.infrastructure.database.models import (
    BrowserLoginPendingRow,
    BrowserSessionRow,
    CustomerRow,
    IdentitySubjectBindingRow,
    TenantRow,
)
from ecommerce_agent.security.actor import ActorContext


def _safe_errors[**P, T](
    operation: Callable[P, Awaitable[T]],
) -> Callable[P, Coroutine[Any, Any, T]]:
    @wraps(operation)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        failure: IdentityErrorCode = "STORAGE_UNAVAILABLE"
        try:
            return await operation(*args, **kwargs)
        except IntegrityError as error:
            constraint = getattr(getattr(error.orig, "__cause__", None), "constraint_name", None)
            if constraint in {"uq_identity_binding_customer", "uq_identity_binding_actor"}:
                failure = "IDENTITY_CONFLICT"
        except (SQLAlchemyError, OSError):
            pass
        # Outside __aexit__ and the exception handler, never retain SQL parameters.
        raise IdentityError(failure)

    return wrapped


def _view(row: BrowserSessionRow) -> BrowserSession:
    return BrowserSession(
        ActorContext(row.tenant_id, row.customer_id, row.actor_subject),
        row.issuer,
        row.csrf_hash,
        row.created_at,
        row.expires_at,
    )


class PostgresBrowserIdentityStore:
    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        max_pending: int = 1000,
        max_sessions: int = 50000,
        max_sessions_per_identity: int = 10,
        identity_capacity_policy: Literal["reject", "evict_oldest"] = "reject",
    ) -> None:
        for value, maximum in (
            (max_pending, 10000),
            (max_sessions, 1000000),
            (max_sessions_per_identity, 100),
        ):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError("Invalid identity capacity.")
        if identity_capacity_policy not in {"reject", "evict_oldest"}:
            raise ValueError("Invalid identity capacity policy.")
        self._factory = session_factory
        self._max_pending = max_pending
        self._max_sessions = max_sessions
        self._max_per_identity = max_sessions_per_identity
        self._identity_capacity_policy = identity_capacity_policy

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        async with self._factory.begin() as session:
            await session.execute(text("SET LOCAL lock_timeout = '3s'"))
            await session.execute(text("SET LOCAL statement_timeout = '5s'"))
            yield session

    async def _admission(self, session: AsyncSession, kind: str) -> datetime:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": "browser-identity:" + kind},
        )
        return cast(datetime, (await session.execute(select(func.clock_timestamp()))).scalar_one())

    @_safe_errors
    async def save_pending(self, challenge: PendingLoginInput) -> None:
        if not isinstance(challenge, PendingLoginInput):
            raise IdentityError("INVALID_LOGIN")
        async with self._transaction() as session:
            now = await self._admission(session, "pending")
            await self._prune_pending(session, now, 500)
            count = await session.scalar(
                select(func.count())
                .select_from(BrowserLoginPendingRow)
                .where(BrowserLoginPendingRow.expires_at > now)
            )
            if count is None or count >= self._max_pending:
                raise IdentityError("CAPACITY_EXCEEDED")
            session.add(
                BrowserLoginPendingRow(
                    state_hash=challenge.state_hash,
                    binding_hash=challenge.binding_hash,
                    nonce_hash=challenge.nonce_hash,
                    code_verifier=challenge.code_verifier,
                    created_at=now,
                    expires_at=now + timedelta(minutes=5),
                )
            )

    @_safe_errors
    async def consume_pending(self, state_hash: str, binding_hash: str) -> PendingLogin:
        require_digest(state_hash)
        require_digest(binding_hash)
        async with self._transaction() as session:
            row = (
                await session.execute(
                    delete(BrowserLoginPendingRow)
                    .where(
                        BrowserLoginPendingRow.state_hash == state_hash,
                        BrowserLoginPendingRow.binding_hash == binding_hash,
                        BrowserLoginPendingRow.expires_at > func.clock_timestamp(),
                    )
                    .returning(BrowserLoginPendingRow)
                )
            ).scalar_one_or_none()
            if row is None:
                raise IdentityError("INVALID_LOGIN")
            return PendingLogin(
                row.state_hash, row.binding_hash, row.code_verifier, row.nonce_hash, row.expires_at
            )

    async def _bind_identity(
        self,
        session: AsyncSession,
        login: VerifiedLogin,
        now: datetime,
    ) -> None:
        actor = login.actor
        tenant = await session.scalar(
            select(TenantRow.id)
            .where(
                TenantRow.id == actor.tenant_id,
            )
            .with_for_update(read=True, key_share=True)
        )
        if tenant is None:
            raise IdentityError("IDENTITY_CONFLICT")
        binding = await session.get(
            IdentitySubjectBindingRow, (actor.tenant_id, login.issuer, actor.subject)
        )
        if binding is not None:
            if binding.customer_id != actor.customer_id:
                raise IdentityError("IDENTITY_CONFLICT")
            return
        other = await session.scalar(
            select(IdentitySubjectBindingRow.actor_subject).where(
                IdentitySubjectBindingRow.tenant_id == actor.tenant_id,
                IdentitySubjectBindingRow.issuer == login.issuer,
                IdentitySubjectBindingRow.customer_id == actor.customer_id,
            )
        )
        if other is not None:
            raise IdentityError("IDENTITY_CONFLICT")
        await session.execute(
            insert(CustomerRow)
            .values(
                tenant_id=actor.tenant_id,
                id=actor.customer_id,
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "id"])
        )
        session.add(
            IdentitySubjectBindingRow(
                tenant_id=actor.tenant_id,
                customer_id=actor.customer_id,
                issuer=login.issuer,
                actor_subject=actor.subject,
                created_at=now,
            )
        )
        await session.flush()

    @_safe_errors
    async def create_session(
        self,
        login: VerifiedLogin,
        session_hash: str,
        csrf_hash: str,
        *,
        replace_session_hash: str | None = None,
    ) -> BrowserSession:
        if not isinstance(login, VerifiedLogin):
            raise IdentityError("INVALID_LOGIN")
        require_digest(session_hash)
        require_digest(csrf_hash)
        if replace_session_hash is not None:
            require_digest(replace_session_hash)
            if replace_session_hash == session_hash:
                raise IdentityError("INVALID_LOGIN")
        async with self._transaction() as session:
            now = await self._admission(session, "session")
            if login.expires_at <= now:
                raise IdentityError("INVALID_LOGIN")
            await self._prune_sessions(session, now, 500)
            if replace_session_hash is not None:
                await session.execute(
                    update(BrowserSessionRow)
                    .where(
                        BrowserSessionRow.session_hash == replace_session_hash,
                        BrowserSessionRow.revoked_at.is_(None),
                    )
                    .values(revoked_at=now)
                )
            active = (
                select(func.count())
                .select_from(BrowserSessionRow)
                .where(
                    BrowserSessionRow.expires_at > now,
                    BrowserSessionRow.revoked_at.is_(None),
                )
            )
            identity_scope = (
                BrowserSessionRow.tenant_id == login.actor.tenant_id,
                BrowserSessionRow.issuer == login.issuer,
                BrowserSessionRow.actor_subject == login.actor.subject,
            )
            own = await session.scalar(active.where(*identity_scope))
            if (
                own is not None
                and own >= self._max_per_identity
                and self._identity_capacity_policy == "evict_oldest"
            ):
                oldest = (
                    select(BrowserSessionRow.session_hash)
                    .where(
                        *identity_scope,
                        BrowserSessionRow.expires_at > now,
                        BrowserSessionRow.revoked_at.is_(None),
                    )
                    .order_by(BrowserSessionRow.created_at, BrowserSessionRow.session_hash)
                    .limit(own - self._max_per_identity + 1)
                    .with_for_update()
                )
                oldest_hashes = tuple(await session.scalars(oldest))
                revoked = await session.execute(
                    update(BrowserSessionRow)
                    .where(
                        *identity_scope,
                        BrowserSessionRow.session_hash.in_(oldest_hashes),
                    )
                    .values(revoked_at=now)
                    .returning(BrowserSessionRow.session_hash)
                    .execution_options(synchronize_session=False)
                )
                if set(revoked.scalars()) != set(oldest_hashes):
                    raise IdentityError("STORAGE_UNAVAILABLE")
                own = await session.scalar(active.where(*identity_scope))
            total = await session.scalar(active)
            if (
                total is None
                or own is None
                or total >= self._max_sessions
                or own >= self._max_per_identity
            ):
                raise IdentityError("CAPACITY_EXCEEDED")
            await self._bind_identity(session, login, now)
            row = BrowserSessionRow(
                session_hash=session_hash,
                csrf_hash=csrf_hash,
                tenant_id=login.actor.tenant_id,
                customer_id=login.actor.customer_id,
                actor_subject=login.actor.subject,
                issuer=login.issuer,
                created_at=now,
                expires_at=min(login.expires_at, now + timedelta(hours=8)),
            )
            session.add(row)
            await session.flush()
            return _view(row)

    @_safe_errors
    async def get_session(self, session_hash: str) -> BrowserSession:
        require_digest(session_hash)
        async with self._transaction() as session:
            row = await session.scalar(
                select(BrowserSessionRow).where(
                    BrowserSessionRow.session_hash == session_hash,
                    BrowserSessionRow.revoked_at.is_(None),
                    BrowserSessionRow.expires_at > func.clock_timestamp(),
                )
            )
            if row is None:
                raise IdentityError("SESSION_EXPIRED")
            return _view(row)

    @_safe_errors
    async def revoke_session(self, session_hash: str) -> None:
        require_digest(session_hash)
        async with self._transaction() as session:
            await session.execute(
                update(BrowserSessionRow)
                .where(
                    BrowserSessionRow.session_hash == session_hash,
                    BrowserSessionRow.revoked_at.is_(None),
                )
                .values(revoked_at=func.clock_timestamp())
            )

    async def _prune_pending(self, session: AsyncSession, now: datetime, limit: int) -> int:
        ids = (
            select(BrowserLoginPendingRow.state_hash)
            .where(
                BrowserLoginPendingRow.expires_at <= now,
            )
            .order_by(BrowserLoginPendingRow.expires_at, BrowserLoginPendingRow.state_hash)
            .limit(limit)
        )
        ids = ids.with_for_update(skip_locked=True)
        result = await session.execute(
            delete(BrowserLoginPendingRow)
            .where(
                BrowserLoginPendingRow.state_hash.in_(ids),
            )
            .returning(BrowserLoginPendingRow.state_hash)
        )
        return len(result.all())

    async def _prune_sessions(self, session: AsyncSession, now: datetime, limit: int) -> int:
        ids = (
            select(BrowserSessionRow.session_hash)
            .where(
                or_(
                    BrowserSessionRow.expires_at <= now,
                    BrowserSessionRow.revoked_at.is_not(None),
                )
            )
            .order_by(BrowserSessionRow.expires_at, BrowserSessionRow.session_hash)
            .limit(limit)
        )
        ids = ids.with_for_update(skip_locked=True)
        result = await session.execute(
            delete(BrowserSessionRow)
            .where(
                BrowserSessionRow.session_hash.in_(ids),
            )
            .returning(BrowserSessionRow.session_hash)
        )
        return len(result.all())

    @_safe_errors
    async def cleanup_expired(self, *, limit: int = 500) -> int:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid cleanup batch size.")
        async with self._transaction() as session:
            now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            removed = await self._prune_pending(session, now, limit)
            return removed + await self._prune_sessions(session, now, limit - removed)
