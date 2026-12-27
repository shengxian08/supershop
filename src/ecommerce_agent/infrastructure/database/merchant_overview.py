"""Single-statement, bounded tenant attention projection after current membership checks."""

from datetime import datetime
from typing import cast

from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.selectable import ScalarSelect

from ecommerce_agent.commerce.merchant_overview import (
    ATTENTION_KINDS,
    COUNT_LIMIT,
    AttentionCount,
    MerchantOverview,
)
from ecommerce_agent.commerce.purchasing import PurchaseError, PurchaseScope
from ecommerce_agent.infrastructure.database.aftersales_models import AfterSaleRow, RefundRow
from ecommerce_agent.infrastructure.database.payment_models import PaymentRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from ecommerce_agent.infrastructure.database.reconciliation_models import (
    ReconciliationEntryRow as Entry,
)
from ecommerce_agent.infrastructure.database.reconciliation_models import (
    ReconciliationRow as Report,
)
from ecommerce_agent.infrastructure.database.reconciliation_review_models import (
    ReconciliationReviewCaseRow as Case,
)


def _count[T](query: Select[tuple[T]]) -> ScalarSelect[int]:
    return (
        select(func.count()).select_from(query.limit(COUNT_LIMIT + 1).subquery()).scalar_subquery()
    )


class PostgresMerchantOverview:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(factory)

    async def read(self, who: PurchaseScope) -> MerchantOverview:
        tenant = who.tenant_id
        bills = (
            select(Entry.ordinal)
            .join(
                Report,
                and_(Report.tenant_id == Entry.tenant_id, Report.id == Entry.reconciliation_id),
            )
            .outerjoin(
                Case,
                and_(
                    Case.tenant_id == Entry.tenant_id,
                    Case.reconciliation_id == Entry.reconciliation_id,
                    Case.ordinal == Entry.ordinal,
                ),
            )
            .where(
                Entry.tenant_id == tenant,
                Report.state == "succeeded",
                Entry.issue != "matched",
                or_(Case.id.is_(None), Case.state == "in_progress"),
            )
        )
        statement = select(
            func.statement_timestamp(),
            _count(
                select(PaymentRow.id).where(
                    PaymentRow.tenant_id == tenant, PaymentRow.state == "review"
                )
            ),
            _count(
                select(AfterSaleRow.id).where(
                    AfterSaleRow.tenant_id == tenant, AfterSaleRow.status == "requested"
                )
            ),
            _count(
                select(AfterSaleRow.id).where(
                    AfterSaleRow.tenant_id == tenant, AfterSaleRow.status == "return_in_transit"
                )
            ),
            _count(
                select(RefundRow.id).where(
                    RefundRow.tenant_id == tenant, RefundRow.state == "review"
                )
            ),
            _count(bills),
        )
        try:
            async with self._db._transaction() as session:
                await self._db._merchant(session, who, manager=True)
                row = (await session.execute(statement)).one()
                counts = (row[1], row[2], row[3], row[4], row[5])
                return MerchantOverview(
                    snapshot_at=cast(datetime, row[0]),
                    buckets=tuple(
                        AttentionCount(
                            kind=kind, count=min(count, COUNT_LIMIT), capped=count > COUNT_LIMIT
                        )
                        for kind, count in zip(ATTENTION_KINDS, counts, strict=True)
                    ),
                )
        except (SQLAlchemyError, OSError):
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE") from None
