"""Opt-in application call tracing. Never records frames, locals or model prompts."""

import asyncio
import hashlib
import inspect
import json
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import AbstractAsyncContextManager
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import lru_cache, wraps
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, ParamSpec, Protocol, TypeVar
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, model_validator

from ecommerce_agent.sessions.models import SessionOwner

type TraceNode = Literal[
    "api", "sessions", "worker", "runtime", "model", "tools", "business", "db", "payment"
]
type TraceValue = StrictStr | StrictInt | StrictBool | None
PACKAGE_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = PACKAGE_ROOT.parent.parent


class TraceSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str = Field(max_length=300)
    line: int = Field(ge=1)
    function: str = Field(max_length=200)
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    position_kind: Literal["function"] = "function"


class TraceObservation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    span_id: UUID
    parent_id: UUID | None = None
    node: TraceNode
    title: str = Field(max_length=100)
    phase: Literal["enter", "exit", "error", "cancelled"]
    occurred_at: datetime
    duration_ms: int | None = Field(default=None, ge=0, le=86_400_000)
    source: TraceSource
    data: dict[str, TraceValue] = Field(default_factory=dict, max_length=12)

    @model_validator(mode="after")
    def bounded(self) -> "TraceObservation":
        if any(
            len(key) > 64 or (isinstance(value, str) and len(value) > 2000)
            for key, value in self.data.items()
        ):
            raise ValueError("Trace summary exceeds its bounds")
        if len(self.model_dump_json().encode()) > 12_288:
            raise ValueError("Trace event exceeds its bounds")
        return self


trace_observer: ContextVar[Callable[[TraceObservation], Awaitable[None]] | None] = ContextVar(
    "code_atlas_trace",
    default=None,
)
_parent: ContextVar[UUID | None] = ContextVar("code_atlas_span", default=None)


class TraceCapture(Protocol):
    def capture(
        self, owner: SessionOwner, request_id: UUID
    ) -> AbstractAsyncContextManager[None]: ...


P = ParamSpec("P")
R = TypeVar("R")


@lru_cache(maxsize=128)
def _read_source(path: str, modified: int, size: int) -> tuple[str, tuple[str, ...]]:
    del modified, size
    content = Path(path).read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(content.encode()).hexdigest(), tuple(content.split("\n"))


def source_position(function: Callable[..., object]) -> TraceSource:
    function = inspect.unwrap(function)
    path = Path(inspect.getfile(function)).resolve()
    stat = path.stat()
    digest, lines = _read_source(str(path), stat.st_mtime_ns, stat.st_size)
    start = function.__code__.co_firstlineno
    line = next(
        (
            index + 1
            for index in range(start - 1, min(len(lines), start + 15))
            if lines[index]
            .lstrip()
            .startswith((f"async def {function.__name__}(", f"def {function.__name__}("))
        ),
        start,
    )
    canonical = (
        "src/ecommerce_agent/" + path.relative_to(PACKAGE_ROOT).as_posix()
        if path.is_relative_to(PACKAGE_ROOT)
        else path.relative_to(PROJECT_ROOT).as_posix()
    )
    return TraceSource(
        path=canonical, line=line, function=function.__qualname__[-200:], sha256=digest
    )


def _value(value: object) -> TraceValue:
    if isinstance(value, str):
        return value[:1999] + "…" if len(value) > 2000 else value
    if value is None or type(value) in (int, bool):
        return value  # type: ignore[return-value]
    if isinstance(value, UUID):
        return str(value)
    if type(value).__name__ in {"ProductFilter", "CartProposalInput", "BuyNowInput"}:
        return _value(
            json.dumps(
                value.model_dump(mode="json", exclude_none=True),  # type: ignore[attr-defined]
                ensure_ascii=False,
            )
        )
    return type(value).__name__


def summarize_result(value: object) -> dict[str, TraceValue]:
    data: dict[str, TraceValue] = {"result_type": type(value).__name__}
    if isinstance(value, (tuple, list)):
        data["returned_count"] = len(value)
    for key in (
        "status",
        "model_steps",
        "tool_calls",
        "quantity",
        "total_amount_minor",
        "product_id",
        "order_id",
        "proposal_id",
        "has_more",
    ):
        item = getattr(value, key, None)
        if item is not None:
            data[key] = _value(item)
    items = getattr(value, "items", None)
    if isinstance(items, (list, tuple)):
        data["returned_count"] = len(items)
    return data


def _input_data(bound: inspect.BoundArguments, names: tuple[str, ...]) -> dict[str, TraceValue]:
    data = {name: _value(bound.arguments[name]) for name in names if name in bound.arguments}
    request = bound.arguments.get("request")
    if request is not None and type(request).__name__ == "ModelRequest":
        data["history_messages"] = len(request.messages)
        data["available_tools"] = len(request.tools)
    if request is not None and type(request).__name__ == "ToolCallRequest":
        from ecommerce_agent.execution.projection import tool_input

        data["tool_name"] = _value(request.name)
        display = tool_input(request)
        data["validated_arguments"] = _value(
            json.dumps(
                {field.key: field.value for field in display.input},
                ensure_ascii=False,
            )
        )
    return data


async def _report(
    callback: Callable[[TraceObservation], Awaitable[None]], event: TraceObservation
) -> None:
    try:
        await callback(event)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Observation must never turn a committed business operation into a retry.
        return


def traced(
    node: TraceNode, title: str, *, inputs: tuple[str, ...] = ()
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Coroutine[Any, Any, R]]]:
    def decorate(function: Callable[P, Awaitable[R]]) -> Callable[P, Coroutine[Any, Any, R]]:
        signature = inspect.signature(function)
        # Bind to the loaded function's source version, not a later edit on disk.
        try:
            position = source_position(function)
        except (OSError, ValueError, TypeError):
            position = None

        @wraps(function)
        async def call(*args: P.args, **kwargs: P.kwargs) -> R:
            callback = trace_observer.get()
            if callback is None or position is None:
                return await function(*args, **kwargs)
            try:
                data = _input_data(signature.bind(*args, **kwargs), inputs)
            except Exception:
                return await function(*args, **kwargs)
            event = TraceObservation(
                span_id=uuid4(),
                parent_id=_parent.get(),
                node=node,
                title=title,
                phase="enter",
                occurred_at=datetime.now(UTC),
                source=position,
                data=data,
            )
            await _report(callback, event)
            token = _parent.set(event.span_id)
            started = perf_counter()
            try:
                result = await function(*args, **kwargs)
            except BaseException as error:
                await _report(
                    callback,
                    event.model_copy(
                        update={
                            "phase": "cancelled"
                            if isinstance(error, asyncio.CancelledError)
                            else "error",
                            "occurred_at": datetime.now(UTC),
                            "duration_ms": min(
                                86_400_000, max(0, round((perf_counter() - started) * 1000))
                            ),
                            "data": {"error_type": type(error).__name__},
                        }
                    ),
                )
                raise
            else:
                await _report(
                    callback,
                    event.model_copy(
                        update={
                            "phase": "exit",
                            "occurred_at": datetime.now(UTC),
                            "duration_ms": min(
                                86_400_000, max(0, round((perf_counter() - started) * 1000))
                            ),
                            "data": summarize_result(result),
                        }
                    ),
                )
                return result
            finally:
                _parent.reset(token)

        return call

    return decorate
