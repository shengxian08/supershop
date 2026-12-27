"""Deterministic external-channel substitutes used only by the portfolio Demo."""

from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.aftersales import RefundCommand, RefundError, RefundSnapshot
from ecommerce_agent.commerce.payments import PaymentCommand, PaymentNotification, ProviderSnapshot
from ecommerce_agent.infrastructure.database.portfolio_refund_models import (
    PortfolioSyntheticRefundRow,
)


class SyntheticPaymentProvider:
    key = "portfolio-synthetic-wechatpay"

    async def create(self, command: PaymentCommand) -> ProviderSnapshot:
        return ProviderSnapshot(
            "processing",
            command.trade_no,
            command.amount_minor,
            command.currency,
        )

    async def query(self, command: PaymentCommand) -> ProviderSnapshot:
        return ProviderSnapshot(
            "paid",
            command.trade_no,
            command.amount_minor,
            command.currency,
            transaction_id=f"SYNTHETIC-{command.trade_no[:24]}",
            paid_at=datetime.now(UTC),
        )

    async def close(self, command: PaymentCommand) -> ProviderSnapshot:
        return ProviderSnapshot("closed", command.trade_no)

    def notification(self, raw: bytes, headers: list[tuple[str, str]]) -> PaymentNotification:
        del raw, headers
        raise ValueError("Portfolio Demo does not accept channel callbacks.")


class SyntheticRefundProvider:
    key = SyntheticPaymentProvider.key
    notification_url = None

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @staticmethod
    def _validate(command: RefundCommand) -> None:
        if (
            type(command.total_minor) is not int
            or type(command.refund_minor) is not int
            or not 1 <= command.total_minor <= 100_000_000
            or command.refund_minor != command.total_minor
            or command.currency != "CNY"
            or not 1 <= len(command.transaction_id) <= 80
        ):
            raise RefundError("REFUND_VERIFICATION_FAILED")

    async def submit(self, command: RefundCommand) -> RefundSnapshot:
        self._validate(command)
        try:
            async with self._factory.begin() as session:
                await session.execute(
                    insert(PortfolioSyntheticRefundRow)
                    .values(
                        refund_id=command.refund_id,
                        payment_id=command.payment_id,
                        transaction_id=command.transaction_id,
                        total_minor=command.total_minor,
                        refund_minor=command.refund_minor,
                        currency=command.currency,
                        channel_refund_id=f"SYNTHETIC-REFUND-{command.refund_no}",
                    )
                    .on_conflict_do_nothing(index_elements=["refund_id"])
                )
                row = await session.get(PortfolioSyntheticRefundRow, command.refund_id)
                if row is None:
                    raise RefundError("REFUND_UNAVAILABLE")
                return self._observed(command, row)
        except SQLAlchemyError:
            raise RefundError("REFUND_UNAVAILABLE") from None

    async def query(self, command: RefundCommand) -> RefundSnapshot:
        self._validate(command)
        try:
            async with self._factory() as session:
                row = await session.get(PortfolioSyntheticRefundRow, command.refund_id)
                return (
                    self._observed(command, row)
                    if row is not None
                    else RefundSnapshot("missing", command.refund_no, command.trade_no)
                )
        except SQLAlchemyError:
            raise RefundError("REFUND_UNAVAILABLE") from None

    @staticmethod
    def _observed(command: RefundCommand, row: PortfolioSyntheticRefundRow) -> RefundSnapshot:
        if (
            row.payment_id != command.payment_id
            or row.transaction_id != command.transaction_id
            or row.total_minor != command.total_minor
            or row.refund_minor != command.refund_minor
            or row.currency != command.currency
        ):
            raise RefundError("REFUND_VERIFICATION_FAILED")
        return RefundSnapshot(
            "succeeded",
            row.refund_id.hex,
            row.payment_id.hex,
            row.total_minor,
            row.refund_minor,
            row.currency,
            row.transaction_id,
            row.channel_refund_id,
            row.accepted_at,
        )
