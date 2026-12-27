"""Privileged database-operator path; never exposed as a self-service HTTP route."""

import unicodedata
from uuid import UUID, uuid4

from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.infrastructure.database.models import (
    CatalogMembershipEventRow,
    CatalogMembershipRow,
    CustomerRow,
)


class CatalogAccessError(Exception):
    def __init__(self) -> None:
        super().__init__("Catalog access change failed; check the target and database.")


async def change_catalog_access(
    session_factory: async_sessionmaker[AsyncSession], *, tenant_id: UUID, customer_id: UUID,
    actor_subject: str, role: str | None, is_active: bool, reason: str,
) -> bool:
    if (
        not isinstance(tenant_id, UUID) or not isinstance(customer_id, UUID)
        or type(is_active) is not bool
        or (role not in {"catalog_editor", "catalog_manager"} if is_active
            else role not in {None, "catalog_editor", "catalog_manager"})
        or not isinstance(actor_subject, str) or not 1 <= len(actor_subject) <= 256
        or not actor_subject.strip()
        or any(unicodedata.category(c).startswith("C") for c in actor_subject)
        or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500
        or any(unicodedata.category(c).startswith("C") for c in reason)
    ):
        raise ValueError("Invalid catalog access change.")
    try:
        async with session_factory() as session, session.begin():
            await session.execute(text("SET LOCAL lock_timeout = '3000ms'"))
            await session.execute(text("SET LOCAL statement_timeout = '5000ms'"))
            await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {
                "key": f"catalog-access:{tenant_id}:{customer_id}:{actor_subject}",
            })
            customer = await session.scalar(select(CustomerRow).where(
                CustomerRow.tenant_id == tenant_id, CustomerRow.id == customer_id,
            ).with_for_update(read=True, key_share=True))
            if customer is None:
                raise CatalogAccessError()
            membership = await session.scalar(select(CatalogMembershipRow).where(
                CatalogMembershipRow.tenant_id == tenant_id,
                CatalogMembershipRow.customer_id == customer_id,
                CatalogMembershipRow.actor_subject == actor_subject,
            ).with_for_update())
            if membership is None and not is_active:
                return False
            if membership is not None and (
                membership.is_active == is_active and (not is_active or membership.role == role)
            ):
                return False
            now = (await session.execute(select(func.clock_timestamp()))).scalar_one()
            if membership is None:
                assert role is not None
                membership = CatalogMembershipRow(
                    tenant_id=tenant_id, customer_id=customer_id, actor_subject=actor_subject,
                    role=role, is_active=True, created_at=now, updated_at=now,
                )
                session.add(membership)
            else:
                if is_active:
                    assert role is not None
                    membership.role = role
                membership.is_active = is_active
                membership.updated_at = now
            session.add(CatalogMembershipEventRow(
                id=uuid4(), tenant_id=tenant_id, customer_id=customer_id,
                actor_subject=actor_subject, role=membership.role, is_active=is_active,
                reason=reason.strip(), occurred_at=now,
            ))
            return True
    except (SQLAlchemyError, OSError):
        raise CatalogAccessError() from None
