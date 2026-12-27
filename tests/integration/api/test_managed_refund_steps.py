from uuid import uuid4

import httpx
import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    StaticActorResolver,
    get_actor_resolver,
    get_execution_steps,
)
from ecommerce_agent.execution.models import StepDisplay, StepEvent
from ecommerce_agent.execution.projection import safe_tool, tool_output
from ecommerce_agent.infrastructure.database.execution_steps import PostgresStepStore
from ecommerce_agent.infrastructure.database.models import CatalogMembershipRow
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolSuccess
from tests.integration.modules.catalog.test_catalog_management import MANAGER
from tests.integration.sessions.test_execution_steps import factory, owner, started

__all__ = ["factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_refund_step_http_exposes_safe_facts_and_revokes_manager_read(
    factory: async_sessionmaker[AsyncSession],
) -> None:
    run_id, store = await started(factory), PostgresStepStore(factory)
    refund_id, case_id = str(uuid4()), str(uuid4())
    call = ToolCallRequest(
        tool_call_id="lookup",
        name="get_managed_refund",
        arguments={"refund_id": refund_id, "order_no": None},
    )
    result = ToolSuccess(
        tool_call_id="lookup",
        tool_name=call.name,
        output={
            "refund_id": refund_id,
            "case_id": case_id,
            "order_no": "ORDER-1",
            "amount_minor": 12900,
            "currency": "CNY",
            "state": "processing",
            "case_status": "refund_processing",
            "order_status": "refund_pending",
            "submitted": True,
            "recovery_available": False,
            "requires_confirmation": False,
        },
    )
    display = tool_output(call, result)
    event = StepEvent(
        sequence=2,
        model_step=1,
        kind="tool",
        tool_name=safe_tool(call.name),
        status="running",
        display=StepDisplay(input=display.input),
    )
    await store.record(owner(), run_id, event)
    await store.record(
        owner(),
        run_id,
        event.model_copy(update={"status": "succeeded", "duration_ms": 1, "display": display}),
    )
    app = create_http_app(app_name="managed-refund-step-test")
    app.dependency_overrides[get_actor_resolver] = lambda: StaticActorResolver(MANAGER)
    app.dependency_overrides[get_execution_steps] = lambda: store
    path = f"/commerce/agent-runs/{run_id}/steps"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get(path)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        step = response.json()["items"][0]
        assert step["tool_name"] == "get_managed_refund"
        fields = {field["key"]: field["value"] for field in step["display"]["output"][0]["fields"]}
        assert fields["refund_id"] == refund_id and fields["state"] == "processing"
        assert fields["submitted"] is True and fields["recovery_available"] is False
        async with factory.begin() as session:
            await session.execute(update(CatalogMembershipRow).values(is_active=False))
        denied = await client.get(path)
        assert denied.status_code == 200 and not denied.json()["items"]
        assert refund_id not in denied.text and case_id not in denied.text
