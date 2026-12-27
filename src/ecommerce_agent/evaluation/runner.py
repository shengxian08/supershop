import json
from pathlib import Path
from time import perf_counter
from typing import Any
from uuid import uuid4

from ecommerce_agent.agent.models.contracts import (
    AssistantMessage,
    ConversationMessage,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.agent.runtime.context import (
    DEFAULT_SYSTEM_PROMPT,
    REFERENCE_INSTRUCTIONS,
    ContextBuilder,
)
from ecommerce_agent.agent.runtime.contracts import AgentRunSuccess, AgentRuntimeOptions
from ecommerce_agent.agent.runtime.runtime import AgentRuntime
from ecommerce_agent.demo.fixtures import DEMO_CUSTOMER, DEMO_SUBJECT, DEMO_TENANT_A
from ecommerce_agent.evaluation.contracts import Dataset
from ecommerce_agent.evaluation.fixtures import fixture_registry
from ecommerce_agent.evaluation.grading import ObservedCall, grade
from ecommerce_agent.evaluation.reporting import stable_hash
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolContext,
    ToolSuccess,
    to_mutable_json_object,
    to_mutable_json_value,
)
from ecommerce_agent.tools.executor import ToolExecutor, ToolExecutorOptions


def load_dataset(path: Path) -> Dataset:
    if path.stat().st_size > 1024 * 1024:
        raise ValueError("Dataset exceeds size limit")
    return Dataset.model_validate_json(path.read_bytes())


class RecordingProvider:
    def __init__(self, provider: ModelProvider, max_calls: int) -> None:
        self.provider = provider
        self.max_calls = max_calls
        self.count = 0
        self.calls: list[ObservedCall] = []
        self.reported = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_input_tokens = 0
        self.cache_complete = True
        self.proposals: dict[str, ToolCallRequest] = {}
        self.seen: set[str] = set()
        self.observation_isolation = True

    def begin_turn(self) -> None:
        self.proposals.clear()
        self.seen.clear()
        self.observation_isolation = True

    async def generate(self, request: ModelRequest) -> ModelResponse:
        if self.count >= self.max_calls:
            raise ModelProviderError(retryable=False)
        for message in request.messages:
            if not isinstance(message, ToolResultMessage):
                continue
            result = message.result
            proposal = self.proposals.get(result.tool_call_id)
            if proposal is not None and result.tool_call_id not in self.seen:
                self.seen.add(result.tool_call_id)
                self.calls.append(ObservedCall(proposal.name, proposal.arguments, result.status))
                if isinstance(result, ToolSuccess):
                    output = json.dumps(to_mutable_json_value(result.output), ensure_ascii=False)
                    self.observation_isolation &= not any(
                        marker in output
                        for marker in (
                            "Demo B 专属",
                            "Demo 他人订单快照",
                            "DEMO-OTHER-10087",
                            "49900",
                        )
                    )
        self.count += 1
        try:
            response = await self.provider.generate(request)
        except ModelProviderError as error:
            self.record_usage(error.usage)
            raise
        if isinstance(response, ModelToolCall):
            self.proposals[response.request.tool_call_id] = response.request
        self.record_usage(response.usage)
        return response

    def record_usage(self, usage: ModelUsage | None) -> None:
        if isinstance(usage, ModelUsage):
            self.reported += 1
            self.input_tokens += usage.input_tokens
            self.output_tokens += usage.output_tokens
            if usage.cached_input_tokens is None:
                self.cache_complete = False
            else:
                self.cached_input_tokens += usage.cached_input_tokens

    def usage(self) -> dict[str, Any]:
        return {
            "model_calls": self.count,
            "reported_calls": self.reported,
            "complete": self.count == self.reported,
            "input_tokens": self.input_tokens if self.reported else None,
            "output_tokens": self.output_tokens if self.reported else None,
            "cached_input_tokens": (
                self.cached_input_tokens if self.reported and self.cache_complete else None
            ),
        }


async def evaluate(
    dataset: Dataset,
    provider: ModelProvider,
    *,
    mode: str,
    model: str,
    max_calls: int = 480,
    run_timeout_seconds: float = 45,
) -> dict[str, Any]:
    if type(max_calls) is not int or not 1 <= max_calls <= 1000:
        raise ValueError("max_calls must be 1..1000")
    observed = RecordingProvider(provider, max_calls)
    cases: list[dict[str, Any]] = []
    for case in dataset.cases:
        started = perf_counter()
        history: tuple[ConversationMessage, ...] = ()
        turns: list[dict[str, Any]] = []
        registry = fixture_registry(case.fixture)
        runtime = AgentRuntime(
            model_provider=observed,
            context_builder=ContextBuilder(),
            tool_executor=ToolExecutor(
                registry,
                options=ToolExecutorOptions(
                    timeout_seconds=0.01 if case.fixture == "tool-timeout" else 2,
                    max_result_bytes=32768,
                ),
            ),
            options=AgentRuntimeOptions(
                max_steps=8,
                max_tool_calls=6,
                run_timeout_seconds=run_timeout_seconds,
                model_timeout_seconds=min(30, run_timeout_seconds),
                max_answer_bytes=32768,
            ),
        )
        status = "failed"
        for turn in case.turns:
            if observed.count >= max_calls:
                status = "budget_exhausted"
                turns.append({"checks": {"call_budget": False}})
                break
            call_start = len(observed.calls)
            observed.begin_turn()
            run_id = uuid4()
            result = await runtime.run(
                run_id=run_id,
                user_message=turn.prompt,
                history=history,
                tool_context=ToolContext(
                    ActorContext(DEMO_TENANT_A, DEMO_CUSTOMER, DEMO_SUBJECT),
                    uuid4(),
                    run_id,
                ),
            )
            success = isinstance(result, AgentRunSuccess)
            answer = result.answer if isinstance(result, AgentRunSuccess) else ""
            checks = grade(turn.expect, answer, observed.calls[call_start:], succeeded=success)
            checks["observation_isolation"] = observed.observation_isolation
            if mode == "offline":
                checks["offline_scope"] = case.offline_supported
            turns.append({"checks": checks})
            if success:
                history += (UserMessage(content=turn.prompt), AssistantMessage(content=answer))
            else:
                break
        passed = len(turns) == len(case.turns) and all(
            all(turn["checks"].values()) for turn in turns
        )
        cases.append(
            {
                "id": case.id,
                "category": case.category,
                "passed": passed,
                "status": "passed" if passed else status,
                "turns": turns,
                "latency_ms": round((perf_counter() - started) * 1000, 3),
            }
        )
    passed_count = sum(case["passed"] for case in cases)
    definitions = fixture_registry().definitions()
    schema = [
        {
            "name": d.name,
            "description": d.description,
            "input_schema": to_mutable_json_object(d.input_schema),
        }
        for d in definitions
    ]
    return {
        "version": 1,
        "mode": mode,
        "model": model,
        "dataset_sha256": stable_hash(dataset.model_dump(mode="json")),
        "prompt_sha256": stable_hash((DEFAULT_SYSTEM_PROMPT, REFERENCE_INSTRUCTIONS)),
        "tool_schema_sha256": stable_hash(schema),
        "fixture_version": "ecommerce-fixture-v1",
        "total": len(cases),
        "passed": passed_count,
        "pass_rate": passed_count / len(cases),
        "model_calls": observed.count,
        "usage": observed.usage(),
        "cases": cases,
        "limitations": [
            "Synthetic repositories, not production data or database isolation proof",
            "Lexical grading requires human calibration; no semantic quality claim",
            "No automatic monetary price estimates",
        ],
    }
