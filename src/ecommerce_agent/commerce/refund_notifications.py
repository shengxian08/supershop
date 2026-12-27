"""Selected authenticated refund facts and durable query-only inbox contracts."""

from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from ecommerce_agent.commerce.aftersales import RefundFailure, RefundSnapshot, RefundWork


@dataclass(frozen=True, slots=True)
class RefundNotification:
    event_id: str
    digest: str
    refund_no: str
    trade_no: str
    transaction_id: str
    channel_refund_id: str
    total_minor: int
    refund_minor: int
    state: Literal["succeeded", "closed", "abnormal"]
    currency: str | None = None


@dataclass(frozen=True, slots=True)
class RefundNotificationWork:
    notification_id: UUID
    provider_key: str
    refund: RefundWork


class RefundNotificationRepository(Protocol):
    async def notify(self, provider_key: str, event: RefundNotification) -> None: ...
    async def claim(self, provider_key: str) -> RefundNotificationWork | None: ...
    async def apply(self, work: RefundNotificationWork, snapshot: RefundSnapshot) -> None: ...
    async def fail(self, work: RefundNotificationWork, code: RefundFailure) -> None: ...
