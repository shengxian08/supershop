"""Refund worker always queries the durable original refund before submission."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from ecommerce_agent.commerce.aftersales import AfterSaleRepository, RefundError, RefundProvider
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry


class AfterSaleService:
    def __init__(
        self,
        repository: AfterSaleRepository,
        provider: RefundProvider | None,
        *,
        deadline_seconds: float = 20,
    ) -> None:
        if not 0 < deadline_seconds <= 30:
            raise ValueError("Refund deadline must fit within the lease.")
        self.repository, self.provider, self._deadline = repository, provider, deadline_seconds

    @property
    def provider_key(self) -> str | None:
        return self.provider.key if self.provider else None

    @property
    def notification_url(self) -> str | None:
        value = getattr(self.provider, "notification_url", None)
        return value if isinstance(value, str) else None

    async def tick(self) -> bool:
        if self.provider is None:
            return False
        reconcile = getattr(self.repository, "reconcile_cancellations", None)
        admitted = (
            await reconcile(self.provider.key, self.notification_url) if callable(reconcile) else 0
        )
        work = await self.repository.claim(self.provider.key)
        if work is None:
            return bool(admitted)
        try:
            async with asyncio.timeout(self._deadline):
                snapshot = await self.provider.query(work.command)
                if snapshot.state == "missing":
                    if (
                        snapshot.refund_no != work.command.refund_no
                        or snapshot.trade_no != work.command.trade_no
                    ):
                        raise RefundError("REFUND_VERIFICATION_FAILED")
                    if not await self.repository.mark_submitted(work):
                        return True
                    snapshot = await self.provider.submit(work.command)
                await self.repository.apply(work, snapshot)
        except TimeoutError:
            await self.repository.fail(work, "REFUND_UNAVAILABLE")
        except RefundError as error:
            await self.repository.fail(work, error.code)
        return True

    @asynccontextmanager
    async def worker(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async with managed_workers(
            BackgroundWorker.REFUND, self.tick, telemetry=telemetry, interval=2, burst=20
        ):
            yield
