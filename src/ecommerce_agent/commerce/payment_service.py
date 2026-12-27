"""Durable payment orchestration with no provider IO inside repository transactions."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from ecommerce_agent.commerce.payments import (
    PaymentError,
    PaymentProvider,
    PaymentRepository,
    ProviderSnapshot,
)
from ecommerce_agent.observability.background import managed_workers
from ecommerce_agent.observability.telemetry import BackgroundWorker, Telemetry


class PaymentService:
    def __init__(
        self,
        repository: PaymentRepository,
        provider: PaymentProvider,
        *,
        deadline_seconds: float = 20,
    ) -> None:
        if not 0 < deadline_seconds <= 30:
            raise ValueError("Payment deadline must fit within the lease.")
        self.repository, self.provider = repository, provider
        self._deadline = deadline_seconds

    async def tick(self) -> bool:
        work = await self.repository.claim(self.provider.key)
        if work is None:
            return False
        try:
            async with asyncio.timeout(self._deadline):
                if not work.submitted:
                    if work.cancel_requested:
                        snapshot = ProviderSnapshot("missing", work.command.trade_no)
                    else:
                        if not await self.repository.mark_submitted(work):
                            return True
                        snapshot = await self.provider.create(work.command)
                else:
                    snapshot = await self.provider.query(work.command)
                    if work.cancel_requested and snapshot.state in {
                        "open",
                        "processing",
                        "missing",
                    }:
                        snapshot = await self.provider.close(work.command)
                    elif not work.cancel_requested and (
                        snapshot.state == "missing"
                        or (snapshot.state == "open" and not work.has_code)
                    ):
                        # Native supports re-entry with the exact original parameters;
                        # this obtains a new QR and invalidates the lost previous code.
                        if not await self.repository.mark_submitted(work):
                            return True
                        snapshot = await self.provider.create(work.command)
                await self.repository.apply(work, snapshot)
        except TimeoutError:
            await self.repository.fail(work, "PAYMENT_UNAVAILABLE")
        except PaymentError as error:
            await self.repository.fail(work, error.code)
        return True

    @asynccontextmanager
    async def worker(self, telemetry: Telemetry | None = None) -> AsyncIterator[None]:
        async with managed_workers(
            BackgroundWorker.PAYMENT, self.tick, telemetry=telemetry, interval=2, burst=20
        ):
            yield
