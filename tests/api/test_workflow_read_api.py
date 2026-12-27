from uuid import UUID, uuid4

import httpx
import pytest

from ecommerce_agent.agent.models.interaction import WorkflowPlan, WorkflowStep
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import StaticActorResolver, get_actor_resolver
from ecommerce_agent.commerce.agent_workflows import WorkflowError, WorkflowPage, WorkflowService
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.security.authentication import AuthenticationError


class Repository:
    def __init__(self) -> None:
        self.plan = WorkflowPlan(
            id=uuid4(),
            title="比较",
            steps=(WorkflowStep(id="compare", kind="compare", title="比较", status="needs_input"),),
        )
        self.actor: ActorContext | None = None
        self.cursor: UUID | None = None

    async def get(self, actor: ActorContext, workflow_id: UUID) -> WorkflowPlan:
        self.actor = actor
        if workflow_id != self.plan.id:
            raise WorkflowError("WORKFLOW_NOT_FOUND")
        return self.plan

    async def list(self, actor: ActorContext, cursor: UUID | None = None) -> WorkflowPage:
        self.actor, self.cursor = actor, cursor
        return WorkflowPage(items=(self.plan,), has_more=False, next_cursor=None)


@pytest.mark.asyncio
async def test_http_workflow_list_detail_and_error_are_no_store() -> None:
    from ecommerce_agent.api.dependencies import get_workflow_service

    repo = Repository()
    actor = ActorContext(uuid4(), uuid4(), "authenticated")
    app = create_http_app(app_name="workflow-test")
    app.dependency_overrides[get_actor_resolver] = lambda: StaticActorResolver(actor)
    app.dependency_overrides[get_workflow_service] = lambda: WorkflowService(repo)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        cursor = uuid4()
        page = await client.get(f"/agent/workflows?cursor={cursor}")
        assert page.status_code == 200, page.text
        assert page.json()["items"][0]["id"] == str(repo.plan.id)
        assert repo.actor == actor and repo.cursor == cursor
        detail = await client.get(f"/agent/workflows/{repo.plan.id}")
        assert detail.json() == repo.plan.model_dump(mode="json")
        missing = await client.get(f"/agent/workflows/{uuid4()}")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "WORKFLOW_NOT_FOUND"
        for response in (page, detail, missing):
            assert response.headers["cache-control"] == "no-store"
        assert (await client.get("/agent/workflows?cursor=invalid")).status_code == 422


@pytest.mark.asyncio
async def test_http_workflows_require_authentication_even_when_storage_is_disabled() -> None:
    from ecommerce_agent.api.dependencies import get_workflow_service

    class Resolver:
        async def resolve(self, request: object) -> ActorContext:
            raise AuthenticationError()

    app = create_http_app(app_name="workflow-auth-test")
    app.dependency_overrides[get_actor_resolver] = lambda: Resolver()
    app.dependency_overrides[get_workflow_service] = lambda: None
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/agent/workflows")
        assert response.status_code == 401
