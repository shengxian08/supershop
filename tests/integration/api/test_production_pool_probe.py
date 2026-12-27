import asyncio

import httpx
import pytest
from sqlalchemy import text

from ecommerce_agent.infrastructure.database.session import DatabaseOptions
from tests.integration.api.test_production_sessions import ProductionHarness, answer_response

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.mark.parametrize("release_during_wait", [True, False])
async def test_pool_probe_distinguishes_transient_background_work_from_held_connection(
    migrated_postgres_url: str,
    release_during_wait: bool,
) -> None:
    harness = ProductionHarness(migrated_postgres_url)
    engine = harness.capture_engine(DatabaseOptions(url=migrated_postgres_url))
    harness.responses.append(answer_response("test"))
    entered, release = asyncio.Event(), asyncio.Event()

    async def background() -> None:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
            entered.set()
            await release.wait()

    held = asyncio.create_task(background())
    delayed = None
    try:
        await asyncio.wait_for(entered.wait(), timeout=3)
        if release_during_wait:

            async def finish_background() -> None:
                await asyncio.sleep(0.02)
                release.set()

            delayed = asyncio.create_task(finish_background())
        response = await harness.model_handler(
            httpx.Request("POST", "https://api.openai.com/v1/responses", json={})
        )
        await response.aclose()
        assert harness.checked_out == ([0] if release_during_wait else [1])
    finally:
        release.set()
        await held
        if delayed is not None:
            await delayed
        await engine.dispose()
