from typing import Any
from uuid import uuid4

import httpx
import pytest

from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    StaticActorResolver,
    get_actor_resolver,
    get_dispatch_proposal_service,
    get_fulfillment_service,
)
from ecommerce_agent.commerce.dispatch_proposals import (
    ConfirmedDispatchItem,
    DispatchProposal,
    DispatchProposalService,
    PreparedDispatchItem,
)
from ecommerce_agent.commerce.fulfillment import FulfillmentService
from ecommerce_agent.infrastructure.database.dispatch_proposals import (
    PostgresDispatchProposalRepository,
)
from ecommerce_agent.infrastructure.database.fulfillment import PostgresFulfillmentRepository
from ecommerce_agent.tools.adapters.propose_order_dispatch_batch import (
    ProposeOrderDispatchBatchTool,
)
from ecommerce_agent.tools.contracts import ToolContext, to_json_object
from tests.integration.commerce.test_dispatch_batch_repository import paid_order
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_http_batch_wire_validation_idempotency_and_fail_closed(
    factory: Any, service: Any
) -> None:
    orders = [(await paid_order(factory, service))[1] for _ in range(2)]
    svc = DispatchProposalService(PostgresDispatchProposalRepository(factory))
    tool = ProposeOrderDispatchBatchTool(svc)
    root = uuid4()
    batch = await tool.invoke(
        context=ToolContext(actor=MANAGER, run_id=uuid4(), operation_run_id=root, trace_id=uuid4()),
        arguments=to_json_object(
            {"order_ids": [str(o.order_id) for o in orders], "carrier": "SF", "revision": 1}
        ),
    )
    assert [i.status for i in batch.items] == ["prepared", "prepared"]
    app = create_http_app(app_name="isolated-batch-test")
    app.dependency_overrides[get_actor_resolver] = lambda: StaticActorResolver(MANAGER)
    app.dependency_overrides[get_dispatch_proposal_service] = lambda: svc
    app.dependency_overrides[get_fulfillment_service] = lambda: FulfillmentService(
        PostgresFulfillmentRepository(factory)
    )
    body = {
        "items": [
            {"proposal_id": str(proposal(i).proposal_id), "digest": proposal(i).digest}
            for i in batch.items
        ]
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        page = await client.get("/commerce/merchant/orders?dispatchable_only=true")
        assert page.status_code == 200 and len(page.json()["items"]) == 2
        invalid: dict[str, Any]
        for invalid in (
            {"items": []},
            {"items": body["items"] * 5},
            {"items": body["items"] * 2},
            {"items": [dict(body["items"][0], carrier="tamper")]},
        ):
            response = await client.post("/commerce/dispatch-proposals/confirm-batch", json=invalid)
            assert response.status_code == 422
        denied = await client.post(
            "/commerce/dispatch-proposals/confirm-batch",
            json={"items": [body["items"][0], {"proposal_id": str(uuid4()), "digest": "b" * 64}]},
        )
        assert denied.status_code == 404
        assert (
            await client.get("/commerce/dispatch-proposals/" + body["items"][0]["proposal_id"])
        ).json()["status"] == "pending"
        confirmed = await client.post("/commerce/dispatch-proposals/confirm-batch", json=body)
        assert confirmed.status_code == 200, confirmed.text
        result = confirmed.json()
        assert set(result) == {"items", "applied_count", "failed_count", "unknown_count"}
        assert (
            result["applied_count"] == 2 and result["failed_count"] == result["unknown_count"] == 0
        )
        assert confirmed.headers["cache-control"] == "no-store"
        assert all(
            set(i) == {"proposal_id", "status", "proposal", "error_code"} for i in result["items"]
        )
        assert all("_synthetic_revision" not in i["proposal"]["input"] for i in result["items"])
        assert (
            await client.post("/commerce/dispatch-proposals/confirm-batch", json=body)
        ).json() == result
        assert not (await client.get("/commerce/merchant/orders?dispatchable_only=true")).json()[
            "items"
        ]
        assert len((await client.get("/commerce/merchant/orders")).json()["items"]) == 2


def proposal(item: PreparedDispatchItem | ConfirmedDispatchItem) -> DispatchProposal:
    assert item.proposal is not None
    return item.proposal
