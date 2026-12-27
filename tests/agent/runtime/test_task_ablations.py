from uuid import uuid4

import pytest

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.state import AgentRunState
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import ToolCallRequest, ToolContext, ToolFailure
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry
from tests.fakes.tools import StubTool


@pytest.mark.asyncio
async def test_unfiltered_experiment_never_expands_executor_authority() -> None:
    executor = ToolExecutor(
        ToolRegistry(
            (
                StubTool("search_products_filtered"),
                StubTool("search_policy"),
                StubTool("get_managed_product"),
            )
        ),
        ToolExecutorOptions(1, 1024),
        filter_task_definitions=False,
    )
    context = ToolContext(
        actor=ActorContext(uuid4(), uuid4(), subject="public"), task_mode="shopping"
    )
    names = {t.name for t in executor.definitions(context)}
    assert "search_policy" in names and "get_managed_product" not in names
    denied = await executor.execute(
        ToolCallRequest(tool_call_id="x", name="search_policy", arguments={}), context
    )
    assert isinstance(denied, ToolFailure)


def test_constraint_memory_ablation_preserves_requery_ids_but_hides_interpreted_constraints() -> (
    None
):
    identifier = uuid4()
    state = AgentRunState(
        run_id=uuid4(),
        user_message="再次选购",
        task_mode="shopping",
        references=SessionReferences(
            product_ids=(identifier,),
            selected_task="shopping",
            selected_constraints={"budget_minor": 600},
        ),
    )
    request = ContextBuilder(task_memory_enabled=False).build(state, ())
    assert request.references.product_ids == (identifier,)
    assert request.references.selected_constraints is None
    assert "budget_minor" not in request.model_dump_json()
    assert state.references.selected_constraints == {"budget_minor": 600}
