from uuid import uuid4

from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.execution.projection import safe_tool, tool_access, tool_input, tool_output
from ecommerce_agent.sessions.progress import SAFE_TOOLS, Progress
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolSuccess,
    to_json_object,
    to_json_value,
)
from tests.unit.test_dispatch_workflow_context import dispatch_proposal, workflow


def test_batch_execution_is_known_manager_scope_with_verified_per_order_refs() -> None:
    plan = workflow()
    order_id = plan.dispatch_context.candidates[0].order_id
    proposal_id = uuid4()
    name = "propose_order_dispatch_batch"
    request = ToolCallRequest(
        tool_call_id="actual-batch-call",
        name=name,
        arguments=to_json_object(
            {"order_ids": [str(order_id)], "carrier": "作品集模拟承运商", "revision": 1}
        ),
    )
    assert safe_tool(name) == name
    assert tool_access(name) == "manager"
    assert name in SAFE_TOOLS
    assert (
        Progress(
            stage="tool",
            model_step_count=1,
            tool_call_count=1,
            usage=RunUsage(),
            tool_name="propose_order_dispatch_batch",
        ).tool_name
        == name
    )
    input = tool_input(request)
    assert {field.key: field.value for field in input.input}["carrier"] == "作品集模拟承运商"
    display = tool_output(
        request,
        ToolSuccess(
            tool_call_id=request.tool_call_id,
            tool_name=name,
            output=to_json_value(
                {
                    "items": [
                        {
                            "order_id": str(order_id),
                            "status": "prepared",
                            "error_code": None,
                            "proposal": dispatch_proposal(plan, order_id, proposal_id),
                        }
                    ]
                }
            ),
        ),
    )
    assert not display.truncated
    fields = {field.key: field.value for field in display.output[0].fields}
    assert fields["order_id"] == str(order_id)
    assert fields["proposal_id"] == str(proposal_id)
    assert fields["tracking_number"] == "SYNTH-" + proposal_id.hex.upper()
    assert "address" not in display.model_dump_json()
