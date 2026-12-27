"""Authenticated callbacks wake a leased query-only worker."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Protocol

from ecommerce_agent.commerce.aftersales import RefundError, RefundProvider
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.commerce.refund_notifications import (
    RefundNotification,
    RefundNotificationRepository,
)
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry


class RefundNotificationProvider(RefundProvider, Protocol):
    def notification(self, raw: bytes, headers: list[tuple[str, str]]) -> RefundNotification: ...


class RefundNotificationService:
    def __init__(
        self,
        repository: RefundNotificationRepository,
        provider: RefundNotificationProvider,
        *,
        deadline_seconds: float = 20,
    ) -> None:
        if not 0 < deadline_seconds <= 20:
            raise ValueError("Notification deadline must fit within the lease.")
        self.repository, self.provider, self._deadline = repository, provider, deadline_seconds

    async def tick(self) -> bool:
        work = await self.repository.claim(self.provider.key)
        if work is None:
            return False
        try:
            async with asyncio.timeout(self._deadline):
                snapshot = await self.provider.query(work.refund.command)
                await self.repository.apply(work, snapshot)
        except TimeoutError:
            await self.repository.fail(work, "REFUND_UNAVAILABLE")
        except RefundError as error:
            await self.repository.fail(work, error.code)
        except PurchaseError:
            await self.repository.fail(work, "REFUND_STORAGE_UNAVAILABLE")
        return True

    @asynccontextmanager
    async def worker(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async with managed_workers(
            BackgroundWorker.REFUND_NOTIFICATION, self.tick,
            telemetry=telemetry, interval=2, burst=20,
        ):
            yield
