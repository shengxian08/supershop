"""Public fault adapter: claim via the real durable worker, then wait to be terminated.

This measures pod/queue recovery only, never model task ability.
"""

import asyncio
import os

from ecommerce_agent.agent.application.persistent import PersistentAgentChatService
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore


class WaitingRunner:
    async def run(self, **kwargs):
        print("synthetic_fault_claimed " + str(kwargs["run_id"]), flush=True)
        await asyncio.sleep(25)
        raise RuntimeError("Fault worker must be interrupted before this point")


async def main():
    if os.environ.get("APP_ENV") != "portfolio-demo":
        raise ValueError("Only the public portfolio drill environment is allowed")
    engine = build_async_engine(
        DatabaseOptions(url=os.environ["ECOMMERCE_AGENT_DATABASE_URL"], pool_size=1, max_overflow=0)
    )
    service = PersistentAgentChatService(
        WaitingRunner(), PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=10)
    )
    try:
        while not await service.work_once():
            await asyncio.sleep(0.1)
    finally:
        await engine.dispose()


asyncio.run(main())
