import pytest
from sqlalchemy import text

from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_engine_and_short_lived_session_reach_postgresql(postgres_url: str) -> None:
    engine = build_async_engine(
        DatabaseOptions(
            url=postgres_url,
            pool_size=2,
            max_overflow=0,
            pool_timeout_seconds=5.0,
            pool_recycle_seconds=300,
        )
    )
    session_factory = build_session_factory(engine)

    try:
        async with session_factory() as session:
            result = await session.scalar(text("SELECT 1"))
        assert result == 1
    finally:
        await engine.dispose()
