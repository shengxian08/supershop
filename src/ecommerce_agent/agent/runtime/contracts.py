import math
from dataclasses import dataclass
from numbers import Real
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ecommerce_agent.agent.models.contracts import NonBlankText
from ecommerce_agent.agent.models.interaction import WorkflowPlan
from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.presentation.models import Presentation


def _normalize_positive_finite_real(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError(f"{name} must be positive and finite")
    try:
        normalized = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError(f"{name} must be positive and finite") from None
    if not math.isfinite(normalized) or normalized <= 0:
        raise ValueError(f"{name} must be positive and finite")
    return normalized


@dataclass(frozen=True, slots=True)
class AgentRuntimeOptions:
    max_steps: int
    max_tool_calls: int
    run_timeout_seconds: float
    model_timeout_seconds: float
    max_answer_bytes: int
    max_input_bytes: int = 262_144
    merchant_strategy: Literal["single", "multi"] = "single"
    max_reserved_tokens: int = 1_000_000
    constraint_memory: bool = True
    model_output_reserve: int = 4096
    conversation_enabled: bool = True
    shopping_dialogue_v2_enabled: bool = False
    # Internal legacy replay adapter only; production V2 composes protocol 2.
    shopping_decision_version: Literal[1, 2] = 2
    quality_strategy: Literal["A", "B", "C"] = "A"

    def __post_init__(self) -> None:
        if self.quality_strategy not in ("A", "B", "C"):
            raise ValueError("Invalid shopping quality strategy")
        if (type(self.shopping_decision_version) is not int
                or self.shopping_decision_version not in (1, 2)):
            raise ValueError('Invalid shopping decision protocol version')
        if (
            type(self.model_output_reserve) is not int
            or not 1 <= self.model_output_reserve <= 1_000_000
        ):
            raise ValueError("Invalid model output token reservation")
        if self.merchant_strategy not in ("single", "multi"):
            raise ValueError("Invalid merchant strategy")
        if (
            type(self.max_reserved_tokens) is not int
            or not 1 <= self.max_reserved_tokens <= 10_000_000
        ):
            raise ValueError("Invalid token budget")
        if type(self.max_input_bytes) is not int or not 1 <= self.max_input_bytes <= 1_000_000:
            raise ValueError("max_input_bytes must be a bounded positive integer")
        if (
            isinstance(self.max_steps, bool)
            or not isinstance(self.max_steps, int)
            or not 1 <= self.max_steps <= 1000
        ):
            raise ValueError("max_steps must be a positive integer")
        if (
            isinstance(self.max_tool_calls, bool)
            or not isinstance(self.max_tool_calls, int)
            or self.max_tool_calls < 0
        ):
            raise ValueError("max_tool_calls must be a non-negative integer")
        for name, value in (
            ("run_timeout_seconds", self.run_timeout_seconds),
            ("model_timeout_seconds", self.model_timeout_seconds),
        ):
            object.__setattr__(
                self,
                name,
                _normalize_positive_finite_real(value, name),
            )
        if (
            isinstance(self.max_answer_bytes, bool)
            or not isinstance(self.max_answer_bytes, int)
            or self.max_answer_bytes <= 0
        ):
            raise ValueError("max_answer_bytes must be a positive integer")


type AgentRunErrorCode = Literal[
    "RUN_TIMEOUT",
    "MODEL_TIMEOUT",
    "MODEL_PROVIDER_FAILED",
    "MAX_STEPS_EXCEEDED",
    "MAX_TOOL_CALLS_EXCEEDED",
    "DUPLICATE_TOOL_CALL_ID",
    "DUPLICATE_TOOL_CALL",
    "TASK_ACCESS_DENIED",
    "INVALID_MODEL_RESPONSE",
    "MODEL_ANSWER_TOO_LARGE",
]


class AgentRunError(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    code: AgentRunErrorCode
    message: NonBlankText = Field(max_length=500)
    retryable: bool = Field(default=False, strict=True)


class AgentRunSuccess(BaseModel):
    usage: RunUsage | None = None
    workflow: WorkflowPlan | None = None
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["success"] = "success"
    run_id: UUID
    answer: NonBlankText
    model_steps: int = Field(ge=1, strict=True)
    tool_calls: int = Field(ge=0, strict=True)
    presentation: Presentation | None = None


class AgentRunFailure(BaseModel):
    usage: RunUsage | None = None
    workflow: WorkflowPlan | None = None
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["error"] = "error"
    run_id: UUID
    error: AgentRunError
    model_steps: int = Field(ge=0, strict=True)
    tool_calls: int = Field(ge=0, strict=True)


type AgentRunResult = AgentRunSuccess | AgentRunFailure
