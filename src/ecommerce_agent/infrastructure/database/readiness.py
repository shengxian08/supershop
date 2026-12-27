import asyncio
import math
from collections.abc import Awaitable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import cast

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

_OPERATION_TASK_NAME = "ecommerce-agent-readiness-operation"


@dataclass(frozen=True, slots=True)
class PostgresReadinessProbe:
    engine: AsyncEngine = field(repr=False)
    timeout_seconds: float
    _operations: set[asyncio.Task[bool]] = field(
        default_factory=set,
        init=False,
        repr=False,
        compare=False,
    )
    _releasing: set[asyncio.Task[bool]] = field(
        default_factory=set,
        init=False,
        repr=False,
        compare=False,
    )
    _closed: bool = field(default=False, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        timeout = self.timeout_seconds
        normalized_timeout: float | None = None
        if not isinstance(timeout, bool) and isinstance(timeout, (int, float)):
            with suppress(OverflowError, ValueError):
                normalized_timeout = float(timeout)
        if (
            normalized_timeout is None
            or not math.isfinite(normalized_timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout_seconds must be a positive finite number")
        object.__setattr__(self, "timeout_seconds", normalized_timeout)

    async def _check_operation(self) -> bool:
        operation = cast(asyncio.Task[bool], asyncio.current_task())
        try:
            async with self.engine.connect() as connection:
                try:
                    await connection.execute(text("SELECT 1"))
                finally:
                    self._releasing.add(operation)
        finally:
            self._releasing.discard(operation)
        return True

    def _operation_done(self, operation: asyncio.Task[bool]) -> None:
        self._operations.discard(operation)
        with suppress(asyncio.CancelledError):
            operation.exception()

    async def _drain_operations(self) -> None:
        operations = tuple(self._operations)
        for operation in operations:
            if (
                not operation.done()
                and operation.cancelling() == 0
                and operation not in self._releasing
            ):
                operation.cancel()
        if operations:
            await asyncio.gather(*operations, return_exceptions=True)
            self._operations.difference_update(operations)

    def aclose(self) -> Awaitable[None]:
        object.__setattr__(self, "_closed", True)
        return self._drain_operations()

    def _cancel_unless_releasing(self, operation: asyncio.Task[bool]) -> None:
        if (
            not operation.done()
            and operation.cancelling() == 0
            and operation not in self._releasing
        ):
            operation.cancel()

    async def check(self) -> bool:
        if self._closed:
            return False
        operation = asyncio.create_task(
            self._check_operation(),
            name=_OPERATION_TASK_NAME,
        )
        self._operations.add(operation)
        operation.add_done_callback(self._operation_done)
        deadline = asyncio.timeout(self.timeout_seconds)
        try:
            async with deadline:
                await asyncio.wait((operation,))
        except TimeoutError:
            self._cancel_unless_releasing(operation)
            return False
        except asyncio.CancelledError:
            self._cancel_unless_releasing(operation)
            raise
        if deadline.expired():
            self._cancel_unless_releasing(operation)
            return False
        try:
            return operation.result()
        except (SQLAlchemyError, OSError):
            return False
