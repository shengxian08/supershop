"""A cancelled shutdown must drain owned PG work before closing its resources."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

import ecommerce_agent.bootstrap as bootstrap
import ecommerce_agent.observability.background as background
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository
from tests.integration.api.test_openai_agent_chat import checked_out_connections
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_cancelled_production_shutdown_releases_owned_pg_work_before_clients_and_engine(
    migrated_postgres_url: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = ProductionHarness(migrated_postgres_url)
    install_remote_stubs(monkeypatch, harness)
    entered, draining, released, exit_app = (
        asyncio.Event(), asyncio.Event(), asyncio.Event(), asyncio.Event()
    )
    owned: asyncio.Task[Any] | None = None
    block_once = True
    resource_closes: list[tuple[str, bool, int | None]] = []
    original_expire = PostgresPurchasingRepository.expire
    original_drain = background.drain_worker_tasks
    original_cleanup = bootstrap._run_owned_cleanup

    async def controlled_expire(repository: PostgresPurchasingRepository) -> int:
        nonlocal owned, block_once
        if not block_once:
            return await original_expire(repository)
        block_once = False
        owned = asyncio.current_task()
        try:
            async with repository._factory.begin() as session:
                await session.execute(text("SELECT 1"))
                entered.set()
                await asyncio.Event().wait()
        finally:
            released.set()
        return 0

    async def observe_drain(
        tasks: list[asyncio.Task[None]], stop: asyncio.Event, *, grace_seconds: float = 2,
    ) -> None:
        if any(task.get_name() == "commerce-reservation_expiry-worker-0" for task in tasks):
            draining.set()
        await original_drain(tasks, stop, grace_seconds=grace_seconds)

    async def observe_cleanup(cleanup: Callable[[], Awaitable[None]]) -> None:
        resource = getattr(cleanup, "__self__", None)
        if isinstance(resource, AsyncEngine):
            resource_closes.append(("engine", released.is_set(), checked_out_connections(resource)))
        elif isinstance(resource, httpx.AsyncClient):
            resource_closes.append(("client", released.is_set(), None))
        await original_cleanup(cleanup)

    monkeypatch.setattr(PostgresPurchasingRepository, "expire", controlled_expire)
    monkeypatch.setattr(background, "drain_worker_tasks", observe_drain)
    monkeypatch.setattr(bootstrap, "_run_owned_cleanup", observe_cleanup)
    app = harness.app()

    async def serve() -> None:
        async with app_lifespan(app):
            await exit_app.wait()

    serving = asyncio.create_task(serve())
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)
        exit_app.set()
        await asyncio.wait_for(draining.wait(), timeout=10)
        serving.cancel("shutdown-during-drain")
        with pytest.raises(asyncio.CancelledError, match="shutdown-during-drain"):
            await serving
        assert owned is not None and owned.done() and released.is_set(), resource_closes
        assert resource_closes and all(worker_done for _, worker_done, _ in resource_closes)
        assert [count for kind, _, count in resource_closes if kind == "engine"] == [0]
        assert all(client.is_closed for client in harness.clients)

        restarted = harness.app()
        async with app_lifespan(restarted), httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted), base_url="https://test",
        ) as client:
            assert (await client.get("/health/ready")).status_code == 200
    finally:
        if not serving.done():
            serving.cancel()
        if owned is not None and not owned.done():
            owned.cancel()
        await asyncio.gather(
            serving, *([owned] if owned is not None else []), return_exceptions=True,
        )
