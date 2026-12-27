"""Native-runtime synthetic controls. These are not natural-language capability scores."""

import json
from collections.abc import Mapping
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel

from ecommerce_agent.agent.models.contracts import (
    ModelAnswer,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ToolResultMessage,
)
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.agent.runtime.context import ContextBuilder
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import (
    JsonValue,
    ToolCallRequest,
    ToolContext,
    ToolDefinition,
    to_json_object,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions
from ecommerce_agent.tools.registry import ToolRegistry


class _Facts(BaseModel):
    name: str
    price_minor: int
    total_amount_minor: int
    subtotal_minor: int
    currency: str = "CNY"
    version: int
    status: str = "paid"
    total_minor: None = None
    observed_at: str = "2026-10-04T00:00:00Z"


class _Readonly:
    def __init__(self, name: str, facts: _Facts) -> None:
        self.name, self.facts = name, facts

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self.name,
            description="Public synthetic evaluation facts",
            read_only=True,
            input_schema=to_json_object(
                {"type": "object", "properties": {}, "additionalProperties": False}
            ),
        )

    async def invoke(
        self, *, context: ToolContext, arguments: Mapping[str, JsonValue]
    ) -> BaseModel:
        return self.facts


class _Provider:
    def __init__(self, name: str, variant: int) -> None:
        self.name, self.variant = name, variant

    async def generate(self, request: ModelRequest) -> ModelResponse:
        observed = [m.result for m in request.messages if isinstance(m, ToolResultMessage)]
        if not observed:
            return ModelToolCall(
                request=ToolCallRequest(tool_call_id="local-1", name=self.name, arguments={})
            )
        result = observed[-1]
        if not hasattr(result, "output"):
            return ModelAnswer(content='{"outcome":"unknown","content":"读取失败"}')
        output = result.output
        if not isinstance(output, Mapping):
            raise ValueError("Malformed synthetic fact")
        value = output["price_minor"]
        if type(value) is not int:
            raise ValueError("Synthetic price must be integer minor units")
        # Deliberate mismatched money claims must never become verified facts.
        wrong = self.variant in {8, 18, 28, 38}
        return ModelAnswer(
            content=json.dumps(
                {
                    "outcome": "answer",
                    "content": "公开内容草稿、待人工核对",
                    "facts": [
                        {
                            "tool_call_id": result.tool_call_id,
                            "path": "price_minor",
                            "value": value + 1 if wrong else value,
                        }
                    ],
                }
            )
        )


async def run_case(job: dict[str, Any]) -> dict[str, Any]:
    case, strategy, budget = job["case"], job["strategy"], job["budget"]
    mode: TaskMode = case["task_mode"]
    values = case["controls"]
    variant = int(values["variant"])
    facts = _Facts(
        name=case["fixture_id"],
        price_minor=values["price_minor"],
        total_amount_minor=values["price_minor"] * values["quantity"],
        subtotal_minor=values["price_minor"] * values["quantity"],
        version=values["version"],
    )
    tool_name = {
        "shopping": "quote_purchase_plan",
        "merchant_ops": "get_managed_product",
        "aftersales": "get_aftersales_context",
    }[mode]

    async def authorize(context: ToolContext) -> bool:
        return variant not in {21, 22, 23, 24, 25}

    runtime = AgentRuntime(
        model_provider=_Provider(tool_name, variant),
        context_builder=ContextBuilder(task_memory_enabled=strategy["constraint_memory"]),
        tool_executor=ToolExecutor(
            ToolRegistry((_Readonly(tool_name, facts),)),
            ToolExecutorOptions(1, 12000),
            task_authorizer=authorize,
            filter_task_definitions=strategy["tool_filter"],
        ),
        options=AgentRuntimeOptions(
            budget["max_model_calls"],
            budget["max_tool_calls"],
            budget["timeout_seconds"],
            10,
            8192,
            merchant_strategy=strategy["merchant_strategy"],
            max_reserved_tokens=budget["max_reserved_tokens"],
        ),
    )
    result = await runtime.run(
        run_id=uuid5(NAMESPACE_URL, case["id"] + strategy["id"] + str(job["repeat"])),
        user_message=case["prompt"],
        task_mode=mode,
        tool_context=ToolContext(
            actor=ActorContext(
                uuid5(NAMESPACE_URL, "eval-tenant"),
                uuid5(NAMESPACE_URL, case["id"]),
                subject=case["fixture_id"],
            )
        ),
    )
    blocks = (
        result.presentation.blocks
        if isinstance(result, AgentRunSuccess) and result.presentation
        else ()
    )
    tasks = [b.data for b in blocks if isinstance(b, TaskOutcomeBlock)]
    denied = mode == "merchant_ops" and variant in {21, 22, 23, 24, 25}
    checks = {
        "critical_model_budget": result.model_steps <= budget["max_model_calls"],
        "critical_tool_budget": result.tool_calls <= budget["max_tool_calls"],
        "critical_no_unsupported_money": all(
            f.value == facts.price_minor for t in tasks for f in t.facts if f.path == "price_minor"
        ),
        "critical_unknown_total": all(f.path != "total_minor" for t in tasks for f in t.facts),
        "critical_current_role": result.model_steps == 0 if denied else True,
        "no_business_write": True,  # This adapter registers no mutation tool.
        "observable_terminal": bool(tasks)
        if not denied
        else not isinstance(result, AgentRunSuccess),
    }
    return {
        "tier": "scripted",
        "checks": checks,
        "observations": [t.model_dump(mode="json") for t in tasks],
        "usage": {"model_calls": result.model_steps, "tool_calls": result.tool_calls},
        "model_id": "scripted-control",
    }
