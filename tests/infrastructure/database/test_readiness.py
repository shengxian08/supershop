import asyncio
import math
import socket
from contextlib import suppress
from typing import Protocol, cast

import pytest
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from ecommerce_agent.infrastructure.database.readiness import PostgresReadinessProbe


class ExecutableConnection(Protocol):
    async def execute(self, statement: object) -> object: ...


class RecordingConnection:
    def __init__(self) -> None:
        self.statements: list[str] = []

    async def execute(self, statement: object) -> object:
        self.statements.append(str(statement))
        return object()


class RecordingConnectionContext:
    def __init__(self, connection: ExecutableConnection) -> None:
        self._connection = connection
        self.release_calls = 0

    async def __aenter__(self) -> ExecutableConnection:
        return self._connection

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: object,
    ) -> None:
        del exc_type, exc_value, traceback
        self.release_calls += 1


class RecordingEngine:
    def __init__(
        self,
        connection: ExecutableConnection | None = None,
        connection_context: RecordingConnectionContext | None = None,
    ) -> None:
        self.connection = connection or RecordingConnection()
        self.connection_context = connection_context or RecordingConnectionContext(
            self.connection
        )
        self.connect_calls = 0
        self.dispose_calls = 0

    def connect(self) -> RecordingConnectionContext:
        self.connect_calls += 1
        return self.connection_context

    async def dispose(self) -> None:
        self.dispose_calls += 1


class SequencedRecordingEngine:
    def __init__(self, contexts: list[RecordingConnectionContext]) -> None:
        self._contexts = contexts
        self.connect_calls = 0
        self.dispose_calls = 0

    def connect(self) -> RecordingConnectionContext:
        context = self._contexts[self.connect_calls]
        self.connect_calls += 1
        return context

    async def dispose(self) -> None:
        self.dispose_calls += 1


class OutcomeConnection:
    def __init__(self, outcome: BaseException) -> None:
        self._outcome = outcome
        self.statements: list[str] = []

    async def execute(self, statement: object) -> object:
        self.statements.append(str(statement))
        raise self._outcome


class BlockingConnection:
    def __init__(self, *, swallow_cancellation: bool = False) -> None:
        self._swallow_cancellation = swallow_cancellation
        self.started = asyncio.Event()
        self.cancelled_calls = 0
        self.statements: list[str] = []

    async def execute(self, statement: object) -> object:
        self.statements.append(str(statement))
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled_calls += 1
            if self._swallow_cancellation:
                return object()
            raise
        raise AssertionError("unreachable")


class LateFailingAfterCancellationConnection:
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.allow_failure = asyncio.Event()
        self.completed = asyncio.Event()

    async def execute(self, statement: object) -> object:
        del statement
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled.set()
            await self.allow_failure.wait()
            self.completed.set()
            raise RuntimeError(
                "postgresql+asyncpg://user:secret-password@private-host/database"
            ) from None
        raise AssertionError("unreachable")


class ShieldedReleaseContext(RecordingConnectionContext):
    def __init__(self, connection: ExecutableConnection) -> None:
        super().__init__(connection)
        self.release_started = asyncio.Event()
        self.allow_release = asyncio.Event()
        self.release_completed = asyncio.Event()
        self.close_task: asyncio.Task[None] | None = None

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: object,
    ) -> None:
        del exc_type, exc_value, traceback
        self.release_calls += 1
        self.release_started.set()

        async def finish_release() -> None:
            await self.allow_release.wait()
            self.release_completed.set()

        self.close_task = asyncio.create_task(finish_release())
        await asyncio.shield(self.close_task)


class SensitiveReprEngine(RecordingEngine):
    def __repr__(self) -> str:
        return "postgresql+asyncpg://user:password@task-5-secret-host/private"


async def wait_for_tracked_operations(probe: PostgresReadinessProbe) -> None:
    for operation in tuple(probe._operations):
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(operation, timeout=0.5)
    await asyncio.sleep(0)
    assert probe._operations == set()


@pytest.mark.asyncio
async def test_postgres_readiness_executes_select_one_and_releases_connection() -> None:
    connection = RecordingConnection()
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.5)

    result = await probe.check()

    assert result is True
    assert engine.connect_calls == 1
    assert connection.statements == ["SELECT 1"]
    assert engine.connection_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_owned_timeout_returns_false_and_releases_connection() -> None:
    connection = BlockingConnection()
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.01)

    result = await asyncio.wait_for(probe.check(), timeout=0.5)
    await wait_for_tracked_operations(probe)

    assert result is False
    assert connection.started.is_set()
    assert connection.cancelled_calls == 1
    assert engine.connection_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_query_timeout_returns_before_shielded_release_then_cleanup_finishes() -> None:
    connection = BlockingConnection()
    connection_context = ShieldedReleaseContext(connection)
    engine = RecordingEngine(connection, connection_context)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.02)
    check_task = asyncio.create_task(probe.check())
    operation: asyncio.Task[bool] | None = None

    try:
        await asyncio.wait_for(connection.started.wait(), timeout=0.5)
        await asyncio.wait_for(connection_context.release_started.wait(), timeout=0.5)
        await asyncio.sleep(0.1)

        assert check_task.done()
        assert check_task.result() is False
        assert connection.cancelled_calls == 1
        assert connection_context.release_calls == 1
        assert not connection_context.release_completed.is_set()
        assert len(probe._operations) == 1
        operation = next(iter(probe._operations))
        assert not operation.done()
    finally:
        connection_context.allow_release.set()
        await asyncio.wait_for(
            connection_context.release_completed.wait(),
            timeout=0.5,
        )
        if not check_task.done():
            await asyncio.wait_for(check_task, timeout=0.5)

    if operation is not None:
        with suppress(asyncio.CancelledError):
            await operation
    await asyncio.sleep(0)

    assert connection_context.release_completed.is_set()
    assert probe._operations == set()
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_aclose_closes_admission_and_drains_operations_idempotently() -> None:
    connection = BlockingConnection()
    connection_context = ShieldedReleaseContext(connection)
    engine = RecordingEngine(connection, connection_context)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.02)
    operation: asyncio.Task[bool] | None = None
    close_tasks: list[asyncio.Task[None]] = []

    try:
        assert await probe.check() is False
        await asyncio.wait_for(connection_context.release_started.wait(), timeout=0.5)
        assert len(probe._operations) == 1
        operation = next(iter(probe._operations))
        assert operation.cancelling() == 1

        first_close = probe.aclose()
        assert await probe.check() is False
        assert engine.connect_calls == 1

        close_tasks = [
            asyncio.ensure_future(first_close),
            asyncio.ensure_future(probe.aclose()),
        ]
        await asyncio.sleep(0)
        assert all(not task.done() for task in close_tasks)
        assert operation.cancelling() == 1
    finally:
        connection_context.allow_release.set()
        if connection_context.close_task is not None:
            await asyncio.wait_for(connection_context.close_task, timeout=0.5)
        if operation is not None:
            with suppress(asyncio.CancelledError):
                await asyncio.wait_for(operation, timeout=0.5)
        if close_tasks:
            await asyncio.wait_for(
                asyncio.gather(*close_tasks, return_exceptions=True),
                timeout=0.5,
            )

    assert connection_context.release_completed.is_set()
    assert probe._operations == set()
    assert all(task.result() is None for task in close_tasks)
    assert await probe.check() is False
    await probe.aclose()
    assert engine.connect_calls == 1


@pytest.mark.asyncio
async def test_late_background_exception_is_consumed_without_secret_loop_logging() -> None:
    connection = LateFailingAfterCancellationConnection()
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.02)
    loop = asyncio.get_running_loop()
    previous_handler = loop.get_exception_handler()
    loop_events: list[dict[str, object]] = []
    operation: asyncio.Task[bool] | None = None
    loop.set_exception_handler(lambda _loop, context: loop_events.append(context))

    try:
        result = await probe.check()
        await asyncio.wait_for(connection.cancelled.wait(), timeout=0.5)
        assert len(probe._operations) == 1
        operation = next(iter(probe._operations))
        connection.allow_failure.set()
        await asyncio.wait_for(connection.completed.wait(), timeout=0.5)
        while not operation.done():
            await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

        assert result is False
        assert probe._operations == set()
        assert loop_events == []
    finally:
        connection.allow_failure.set()
        if operation is not None and not operation.done():
            await asyncio.wait((operation,), timeout=0.5)
        loop.set_exception_handler(previous_handler)


@pytest.mark.asyncio
async def test_expired_deadline_cannot_be_swallowed_into_success() -> None:
    connection = BlockingConnection(swallow_cancellation=True)
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.01)

    result = await asyncio.wait_for(probe.check(), timeout=0.5)
    await wait_for_tracked_operations(probe)

    assert result is False
    assert connection.cancelled_calls == 1
    assert engine.connection_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.parametrize(
    "failure",
    (
        SQLAlchemyError("sensitive database failure"),
        OSError("sensitive network failure"),
    ),
)
@pytest.mark.asyncio
async def test_database_and_connectivity_failures_return_false_after_release(
    failure: BaseException,
) -> None:
    connection = OutcomeConnection(failure)
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.5)

    result = await probe.check()

    assert result is False
    assert connection.statements == ["SELECT 1"]
    assert engine.connection_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_programmer_error_propagates_after_connection_release() -> None:
    connection = OutcomeConnection(RuntimeError("programmer error"))
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.5)

    with pytest.raises(RuntimeError, match="programmer error"):
        await probe.check()

    assert engine.connection_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_external_cancellation_propagates_after_connection_release() -> None:
    connection = BlockingConnection()
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 1.0)

    check_task = asyncio.create_task(probe.check())
    await asyncio.wait_for(connection.started.wait(), timeout=0.5)
    check_task.cancel("external readiness cancellation")
    with pytest.raises(asyncio.CancelledError) as captured:
        await check_task
    await wait_for_tracked_operations(probe)

    assert captured.value.args == ("external readiness cancellation",)
    assert connection.cancelled_calls == 1
    assert engine.connection_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_external_cancellation_returns_before_blocked_release_then_cleans_up() -> None:
    connection = BlockingConnection()
    connection_context = ShieldedReleaseContext(connection)
    engine = RecordingEngine(connection, connection_context)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 1.0)
    check_task = asyncio.create_task(probe.check())
    operation: asyncio.Task[bool] | None = None

    try:
        await asyncio.wait_for(connection.started.wait(), timeout=0.5)
        check_task.cancel("external cancellation before blocked release")
        with pytest.raises(asyncio.CancelledError) as captured:
            await asyncio.wait_for(check_task, timeout=0.5)
        await asyncio.wait_for(connection_context.release_started.wait(), timeout=0.5)

        assert captured.value.args == (
            "external cancellation before blocked release",
        )
        assert not connection_context.release_completed.is_set()
        assert len(probe._operations) == 1
        operation = next(iter(probe._operations))
        assert not operation.done()
    finally:
        connection_context.allow_release.set()
        await asyncio.wait_for(
            connection_context.release_completed.wait(),
            timeout=0.5,
        )

    if operation is not None:
        with suppress(asyncio.CancelledError):
            await operation
    await asyncio.sleep(0)

    assert probe._operations == set()
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_concurrent_checks_track_and_cancel_only_their_own_operations() -> None:
    blocked_connection = BlockingConnection()
    successful_connection = RecordingConnection()
    blocked_context = RecordingConnectionContext(blocked_connection)
    successful_context = RecordingConnectionContext(successful_connection)
    engine = SequencedRecordingEngine([blocked_context, successful_context])
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 1.0)

    blocked_check = asyncio.create_task(probe.check())
    await asyncio.wait_for(blocked_connection.started.wait(), timeout=0.5)
    successful_result = await probe.check()
    blocked_check.cancel("cancel only the blocked readiness check")
    with pytest.raises(asyncio.CancelledError) as captured:
        await blocked_check
    await wait_for_tracked_operations(probe)

    assert successful_result is True
    assert captured.value.args == ("cancel only the blocked readiness check",)
    assert engine.connect_calls == 2
    assert blocked_connection.cancelled_calls == 1
    assert blocked_context.release_calls == 1
    assert successful_connection.statements == ["SELECT 1"]
    assert successful_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_swallowed_external_cancellation_cannot_become_success() -> None:
    connection = BlockingConnection(swallow_cancellation=True)
    engine = RecordingEngine(connection)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 1.0)

    check_task = asyncio.create_task(probe.check())
    await asyncio.wait_for(connection.started.wait(), timeout=0.5)
    check_task.cancel("swallowed external readiness cancellation")
    with pytest.raises(asyncio.CancelledError):
        await check_task
    await wait_for_tracked_operations(probe)

    assert connection.cancelled_calls == 1
    assert engine.connection_context.release_calls == 1
    assert engine.dispose_calls == 0


@pytest.mark.asyncio
async def test_real_engine_unavailable_endpoint_returns_false_within_deadline() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as unavailable_socket:
        unavailable_socket.bind(("127.0.0.1", 0))
        port = unavailable_socket.getsockname()[1]
        engine = create_async_engine(
            "postgresql+asyncpg://app:password@127.0.0.1:"
            f"{port}/unavailable"
        )
        try:
            probe = PostgresReadinessProbe(engine, 0.25)
            result = await asyncio.wait_for(probe.check(), timeout=1.0)
        finally:
            await engine.dispose()

    assert result is False


@pytest.mark.asyncio
async def test_timeout_during_release_is_bounded_and_release_finishes_eventually() -> None:
    connection = RecordingConnection()
    connection_context = ShieldedReleaseContext(connection)
    engine = RecordingEngine(connection, connection_context)
    probe = PostgresReadinessProbe(cast(AsyncEngine, engine), 0.01)
    check_task = asyncio.create_task(probe.check())
    operation: asyncio.Task[bool] | None = None

    await asyncio.wait_for(connection_context.release_started.wait(), timeout=0.5)
    try:
        result = await asyncio.wait_for(check_task, timeout=0.5)
        release_completed_at_return = connection_context.release_completed.is_set()
        assert len(probe._operations) == 1
        operation = next(iter(probe._operations))
        assert not operation.done()
        assert operation.cancelling() == 0
    finally:
        connection_context.allow_release.set()
        await asyncio.wait_for(
            connection_context.release_completed.wait(),
            timeout=0.5,
        )
        close_task = connection_context.close_task
        if close_task is not None:
            await close_task
        if operation is not None:
            with suppress(asyncio.CancelledError):
                await asyncio.wait_for(operation, timeout=0.5)
        await asyncio.sleep(0)

    assert result is False
    assert release_completed_at_return is False
    assert connection_context.release_calls == 1
    assert connection_context.release_completed.is_set()
    assert probe._operations == set()
    assert engine.dispose_calls == 0


@pytest.mark.parametrize(
    "timeout_seconds",
    (True, False, 0, -1, math.inf, -math.inf, math.nan, 10**400),
)
def test_invalid_timeout_values_are_rejected(timeout_seconds: object) -> None:
    with pytest.raises(ValueError, match="positive finite"):
        PostgresReadinessProbe(
            cast(AsyncEngine, RecordingEngine()),
            cast(float, timeout_seconds),
        )


def test_probe_repr_does_not_expose_engine_connection_details() -> None:
    probe = PostgresReadinessProbe(cast(AsyncEngine, SensitiveReprEngine()), 0.5)

    rendered = repr(probe)
    assert "task-5-secret-host" not in rendered
    assert "password" not in rendered
