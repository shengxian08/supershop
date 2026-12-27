"""Transport regressions with delayed real trace spans, without model calls."""

import asyncio
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from ecommerce_agent.execution.trace import TraceObservation, trace_observer, traced
from ecommerce_agent.portfolio.code_atlas import install_code_atlas
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER
from ecommerce_agent.portfolio.identity import PortfolioActorResolver, PortfolioIdentityService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.sessions.models import SessionOwner


class DelayedJournal:
    def __init__(self) -> None:
        self.rows: list[TraceObservation] = []
        self.status = "running"
        self.request_id = uuid4()
        self.calls = 0
        self.stale_page = False

    async def record(self, event: TraceObservation) -> None:
        if event.phase != "enter":
            await asyncio.sleep(0.8)
        self.rows.append(event)

    async def read(
        self, owner: SessionOwner, request_id: UUID, after: int = 0
    ) -> dict[str, object]:
        self.calls += 1
        entered = {event.span_id for event in self.rows if event.phase == "enter"}
        finished = {event.span_id for event in self.rows if event.phase != "enter"}
        worker_done = any(event.node == "worker" and event.phase != "enter" for event in self.rows)
        events = [
            {"sequence": i + 1, **event.model_dump(mode="json")}
            for i, event in enumerate(self.rows)
            if i + 1 > after
        ]
        if self.stale_page and self.calls == 2:
            events = []  # Simulate a later lifecycle snapshot than the item SELECT.
        return {
            "version": 1,
            "client_request_id": str(request_id),
            "run_id": str(request_id),
            "session_id": str(request_id),
            "status": self.status,
            "events": events,
            "last_sequence": len(self.rows),
            "has_more": False,
            "truncated": False,
            "recording_error": False,
            "trace_complete": worker_done and entered <= finished,
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("metadata_ahead", [False, True])
async def test_sse_drains_root_return_and_final_cursor(
    monkeypatch: pytest.MonkeyPatch,
    metadata_ahead: bool,
) -> None:
    async def actor(self: PortfolioActorResolver, request: Request) -> ActorContext:
        return PORTFOLIO_CUSTOMER

    monkeypatch.setattr(PortfolioActorResolver, "resolve", actor)
    journal = DelayedJournal()
    app = FastAPI()
    app.state.code_atlas_journal = journal
    install_code_atlas(app, PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32))

    @traced("db", "commit terminal")
    async def finish() -> None:
        journal.status = "succeeded"

    @traced("worker", "Worker execution")
    async def worker() -> None:
        await finish()

    token = trace_observer.set(journal.record)
    try:
        task = asyncio.create_task(worker())
    finally:
        trace_observer.reset(token)
    if metadata_ahead:
        await task
        journal.stale_page = True
    else:
        await asyncio.sleep(0.01)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8002"
    ) as client:
        response = await client.get(f"/demo/code-atlas/requests/{journal.request_id}/events")
    assert task.done()
    await task
    ids = [int(line[4:]) for line in response.text.splitlines() if line.startswith("id: ")]
    assert ids == [1, 2, 3, 4]
    assert "event: complete" in response.text
