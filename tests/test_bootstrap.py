import asyncio
import inspect
import logging
import traceback
from typing import cast
from unittest.mock import AsyncMock
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import Request

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.agent.models.contracts import ModelAnswer, ModelRequest, ModelResponse
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    StaticActorResolver,
    clear_api_dependencies,
    get_actor_resolver,
    get_agent_chat_service,
    get_readiness_probe,
    install_api_dependencies,
)
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.readiness import PostgresReadinessProbe
from ecommerce_agent.infrastructure.models.openai_responses import OpenAIResponsesOptions
from ecommerce_agent.security.actor import ActorContext

TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")
OPENAI_KEY_SENTINEL = "task-4-openai-key-must-never-leak"
DATABASE_CONTEXT_SENTINEL = "task-4-database-context-must-never-leak"


class CallerOwnedProvider:
    def __init__(self) -> None:
        self.close_calls = 0

    async def generate(self, request: ModelRequest) -> ModelResponse:
        del request
        return ModelAnswer(content="unused")

    async def close(self) -> None:
        self.close_calls += 1


class CallerOwnedResolver:
    def __init__(self) -> None:
        self.close_calls = 0

    async def resolve(self, request: Request) -> ActorContext:
        del request
        return ActorContext(TENANT_ID, CUSTOMER_ID)

    async def close(self) -> None:
        self.close_calls += 1


def valid_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": AppEnvironment.TESTING,
        "database_url": "postgresql+asyncpg://app:secret@localhost/ecommerce",
        "development_tenant_id": TENANT_ID,
        "development_customer_id": CUSTOMER_ID,
    }
    values.update(overrides)
    return Settings.model_validate(values)


def valid_openai_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "openai_api_key": OPENAI_KEY_SENTINEL,
        "openai_model": "example-model",
    }
    values.update(overrides)
    return valid_settings(**values)


@pytest.fixture(autouse=True)
def disable_real_log_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootstrap, "configure_logging", lambda level: None)


@pytest.fixture(autouse=True)
def released_database_for_lifecycle_fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    # This module exercises resource ownership with non-SQL fake engines.
    # Guard refusal and real PostgreSQL behavior are tested in tests/operations.
    monkeypatch.setattr(bootstrap, "ensure_recovery_released", AsyncMock())


def test_create_app_requires_database_url_before_resource_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine_calls: list[object] = []
    monkeypatch.setattr(
        bootstrap,
        "build_async_engine",
        lambda options: engine_calls.append(options),
    )

    with pytest.raises(
        bootstrap.BootstrapConfigurationError,
        match="Database URL is required",
    ):
        bootstrap.create_app(
            settings=Settings(
                development_tenant_id=TENANT_ID,
                development_customer_id=CUSTOMER_ID,
            ),
            model_provider=CallerOwnedProvider(),
        )

    assert engine_calls == []


@pytest.mark.parametrize(
    "database_url",
    (
        "not a sqlalchemy url",
        "sqlite+aiosqlite:///local.db",
        "postgresql://user:password@host/database",
    ),
)
def test_create_app_rejects_malformed_or_wrong_driver_without_leaking_value(
    database_url: str,
) -> None:
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        bootstrap.create_app(
            settings=valid_settings(database_url=database_url),
            model_provider=CallerOwnedProvider(),
        )

    assert str(captured.value) == "Database URL must be a valid postgresql+asyncpg URL."
    assert database_url not in str(captured.value)
    assert "password" not in str(captured.value)


def test_malformed_database_url_drops_raw_exception_context_and_is_log_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    database_url = (
        "postgresql+asyncpg://app:password@localhost:"
        f"{DATABASE_CONTEXT_SENTINEL}/ecommerce"
    )

    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        bootstrap._database_options(valid_settings(database_url=database_url))

    error = captured.value
    logging.getLogger("tests.bootstrap.security").error(
        "sanitized bootstrap failure",
        exc_info=(type(error), error, error.__traceback__),
    )
    rendered = (
        str(error),
        repr(error),
        "".join(traceback.format_exception(error)),
        caplog.text,
    )
    assert str(error) == "Database URL must be a valid postgresql+asyncpg URL."
    assert error.__cause__ is None
    assert error.__context__ is None
    assert all(DATABASE_CONTEXT_SENTINEL not in value for value in rendered)
    assert all(database_url not in value for value in rendered)
    assert all("password" not in value for value in rendered)


def test_implicit_development_actor_requires_both_server_uuids() -> None:
    with pytest.raises(
        bootstrap.BootstrapConfigurationError,
        match="Development tenant and customer IDs are required",
    ):
        bootstrap.create_app(
            settings=valid_settings(development_customer_id=None),
            model_provider=CallerOwnedProvider(),
        )


def test_production_fails_closed_without_explicit_actor_resolver() -> None:
    with pytest.raises(
        bootstrap.BootstrapConfigurationError,
        match="explicit Actor resolver is required in production",
    ):
        bootstrap.create_app(
            settings=valid_settings(environment=AppEnvironment.PRODUCTION),
            model_provider=CallerOwnedProvider(),
        )


def test_production_accepts_caller_owned_actor_resolver_without_dev_identity() -> None:
    resolver = CallerOwnedResolver()

    app = bootstrap.create_app(
        settings=valid_settings(
            environment=AppEnvironment.PRODUCTION,
            development_tenant_id=None,
            development_customer_id=None,
        ),
        model_provider=CallerOwnedProvider(),
        actor_resolver=resolver,
    )

    assert isinstance(app, FastAPI)


def test_production_rejects_explicit_static_actor_resolver() -> None:
    resolver = StaticActorResolver(ActorContext(TENANT_ID, CUSTOMER_ID))

    with pytest.raises(
        bootstrap.BootstrapConfigurationError,
        match="Static Actor resolver is not allowed in production",
    ):
        bootstrap.create_app(
            settings=valid_settings(
                environment=AppEnvironment.PRODUCTION,
                development_tenant_id=None,
                development_customer_id=None,
            ),
            model_provider=CallerOwnedProvider(),
            actor_resolver=resolver,
        )


def test_public_factory_signatures_preserve_injected_and_configured_contracts() -> None:
    injected = inspect.signature(bootstrap.create_app)
    configured = inspect.signature(bootstrap.create_openai_app)

    assert tuple(injected.parameters) == (
        "settings",
        "model_provider",
        "actor_resolver",
    )
    assert all(
        parameter.kind is inspect.Parameter.KEYWORD_ONLY
        for parameter in injected.parameters.values()
    )
    assert injected.parameters["actor_resolver"].default is None
    assert tuple(configured.parameters) == ("settings",)
    assert configured.parameters["settings"].kind is inspect.Parameter.KEYWORD_ONLY


class RecordingEngine:
    def __init__(self, events: list[str] | None = None, label: str = "engine") -> None:
        self.dispose_calls = 0
        self._events = events
        self._label = label

    async def dispose(self) -> None:
        self.dispose_calls += 1
        if self._events is not None:
            self._events.append(f"{self._label}.dispose")


class LifecycleReadinessConnection:
    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def execute(self, statement: object) -> object:
        del statement
        self.started.set()
        return object()


class LifecycleReadinessContext:
    def __init__(
        self,
        connection: LifecycleReadinessConnection,
        events: list[str],
        label: str,
    ) -> None:
        self._connection = connection
        self._events = events
        self._label = label
        self.release_started = asyncio.Event()
        self.allow_release = asyncio.Event()
        self.release_completed = asyncio.Event()
        self.close_task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> LifecycleReadinessConnection:
        return self._connection

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: object,
    ) -> None:
        del exc_type, exc_value, traceback
        self.release_started.set()

        async def finish_release() -> None:
            await self.allow_release.wait()
            self._events.append(f"{self._label}.release")
            self.release_completed.set()

        self.close_task = asyncio.create_task(finish_release())
        await asyncio.shield(self.close_task)


class LifecycleReadinessEngine(RecordingEngine):
    def __init__(
        self,
        contexts: list[LifecycleReadinessContext],
        events: list[str],
    ) -> None:
        super().__init__(events)
        self._contexts = contexts
        self.connect_calls = 0

    def connect(self) -> LifecycleReadinessContext:
        context = self._contexts[self.connect_calls]
        self.connect_calls += 1
        return context


class RecordingClient:
    def __init__(self, events: list[str] | None = None, label: str = "client") -> None:
        self.close_calls = 0
        self._events = events
        self._label = label

    async def aclose(self) -> None:
        self.close_calls += 1
        if self._events is not None:
            self._events.append(f"{self._label}.close")


class BlockingRecordingEngine(RecordingEngine):
    def __init__(self, events: list[str], label: str = "engine") -> None:
        super().__init__(events, label)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.completed_calls = 0
        self.active_calls = 0

    async def dispose(self) -> None:
        self.dispose_calls += 1
        self.active_calls += 1
        self.started.set()
        try:
            await self.release.wait()
            self.completed_calls += 1
            if self._events is not None:
                self._events.append(f"{self._label}.dispose")
        finally:
            self.active_calls -= 1


class BlockingRecordingClient(RecordingClient):
    def __init__(self, events: list[str], label: str = "client") -> None:
        super().__init__(events, label)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.completed_calls = 0
        self.active_calls = 0

    async def aclose(self) -> None:
        self.close_calls += 1
        self.active_calls += 1
        self.started.set()
        try:
            await self.release.wait()
            self.completed_calls += 1
            if self._events is not None:
                self._events.append(f"{self._label}.close")
        finally:
            self.active_calls -= 1


class FailingRecordingClient(RecordingClient):
    async def aclose(self) -> None:
        self.close_calls += 1
        if self._events is not None:
            self._events.append(f"{self._label}.close")
        raise RuntimeError("client cleanup failed")


class BlockingFailingRecordingClient(BlockingRecordingClient):
    async def aclose(self) -> None:
        self.close_calls += 1
        self.active_calls += 1
        self.started.set()
        try:
            await self.release.wait()
            self.completed_calls += 1
            if self._events is not None:
                self._events.append(f"{self._label}.close")
            try:
                raise ValueError("original cleanup context")
            except ValueError as original_error:
                raise RuntimeError(
                    "client cleanup failed after cancellation"
                ) from original_error
        finally:
            self.active_calls -= 1


def pending_owned_cleanup_tasks() -> list[asyncio.Task[object]]:
    current = asyncio.current_task()
    return [
        task
        for task in asyncio.all_tasks()
        if task is not current
        and not task.done()
        and task.get_name() == "ecommerce-agent-owned-cleanup"
    ]


@pytest.mark.parametrize(
    ("overrides", "expected_message"),
    (
        (
            {"openai_api_key": None, "openai_model": "example-model"},
            "OpenAI API key is required.",
        ),
        (
            {"openai_api_key": "   ", "openai_model": "example-model"},
            "OpenAI API key is required.",
        ),
        (
            {"openai_api_key": OPENAI_KEY_SENTINEL, "openai_model": None},
            "OpenAI model is required.",
        ),
    ),
)
def test_configured_factory_rejects_missing_openai_values_before_resources(
    monkeypatch: pytest.MonkeyPatch,
    overrides: dict[str, object],
    expected_message: str,
) -> None:
    engine_calls: list[object] = []
    client_calls: list[object] = []
    monkeypatch.setattr(
        bootstrap,
        "build_async_engine",
        lambda options: engine_calls.append(options),
    )
    monkeypatch.setattr(
        bootstrap,
        "_build_openai_http_client",
        lambda: client_calls.append(object()),
        raising=False,
    )
    settings = valid_settings(**overrides)

    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        bootstrap.create_openai_app(settings=settings)

    assert str(captured.value) == expected_message
    assert OPENAI_KEY_SENTINEL not in str(captured.value)
    assert engine_calls == []
    assert client_calls == []


def test_invalid_openai_options_drop_validation_context_and_are_log_safe(
    caplog: pytest.LogCaptureFixture,
) -> None:
    values = valid_openai_settings().model_dump()
    values["openai_max_output_tokens"] = 0
    settings = Settings.model_construct(**values)

    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        bootstrap._openai_options(settings)

    error = captured.value
    logging.getLogger("tests.bootstrap.security").error(
        "sanitized bootstrap failure",
        exc_info=(type(error), error, error.__traceback__),
    )
    rendered = (
        str(error),
        repr(error),
        "".join(traceback.format_exception(error)),
        caplog.text,
    )
    assert str(error) == "OpenAI configuration is invalid."
    assert error.__cause__ is None
    assert error.__context__ is None
    assert all(OPENAI_KEY_SENTINEL not in value for value in rendered)


def test_configured_factory_rejects_production_before_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine_calls: list[object] = []
    client_calls: list[object] = []
    monkeypatch.setattr(
        bootstrap,
        "build_async_engine",
        lambda options: engine_calls.append(options),
    )
    monkeypatch.setattr(
        bootstrap,
        "_build_openai_http_client",
        lambda: client_calls.append(object()),
        raising=False,
    )

    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        bootstrap.create_openai_app(
            settings=valid_openai_settings(environment=AppEnvironment.PRODUCTION)
        )

    assert str(captured.value) == (
        "Configured OpenAI application is not available in production."
    )
    assert OPENAI_KEY_SENTINEL not in str(captured.value)
    assert engine_calls == []
    assert client_calls == []


def test_openai_http_client_has_explicit_safe_transport_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sentinel = object()
    captured: dict[str, object] = {}

    def construct_client(**kwargs: object) -> object:
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(httpx, "AsyncClient", construct_client)

    client = bootstrap._build_openai_http_client()

    assert client is sentinel
    assert captured["verify"] is True
    assert captured["follow_redirects"] is False
    assert "transport" not in captured
    timeout = captured["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.connect == 5.0
    assert timeout.pool == 5.0
    assert timeout.write == 5.0
    assert timeout.read is None


def request_for(app: FastAPI) -> Request:
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/agent/chat",
            "headers": [],
            "app": app,
        }
    )


def test_settings_map_exactly_to_existing_option_objects() -> None:
    settings = valid_settings(
        database_pool_size=7,
        database_max_overflow=2,
        database_pool_timeout_seconds=3.5,
        database_pool_recycle_seconds=900,
        agent_max_steps=6,
        agent_max_tool_calls=3,
        agent_run_timeout_seconds=20.0,
        agent_model_timeout_seconds=8.0,
        agent_max_answer_bytes=4_096,
        tool_timeout_seconds=2.5,
        tool_max_result_bytes=8_192,
    )

    database = bootstrap._database_options(settings)
    runtime = bootstrap._runtime_options(settings)
    tool = bootstrap._tool_options(settings)

    configured_url = settings.database_url
    assert isinstance(configured_url, SecretStr)
    assert database.url == configured_url.get_secret_value()
    assert database.pool_size == 7
    assert database.max_overflow == 2
    assert database.pool_timeout_seconds == 3.5
    assert database.pool_recycle_seconds == 900
    assert runtime.max_steps == 6
    assert runtime.max_tool_calls == 3
    assert runtime.run_timeout_seconds == 20.0
    assert runtime.model_timeout_seconds == 8.0
    assert runtime.max_answer_bytes == 4_096
    assert tool.timeout_seconds == 2.5
    assert tool.max_result_bytes == 8_192


def test_database_options_repr_does_not_expose_connection_secret() -> None:
    database_url = (
        "postgresql+asyncpg://app:task-4-database-password@localhost/ecommerce"
    )

    options = bootstrap._database_options(valid_settings(database_url=database_url))

    rendered = repr(options)
    assert database_url not in rendered
    assert "task-4-database-password" not in rendered


@pytest.mark.asyncio
async def test_engine_is_lazy_dependencies_exist_only_in_lifespan_and_dispose_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = RecordingEngine()
    engine_options: list[object] = []
    fake_factory = cast(async_sessionmaker[AsyncSession], object())

    def build_engine(options: object) -> RecordingEngine:
        engine_options.append(options)
        return engine

    monkeypatch.setattr(bootstrap, "build_async_engine", build_engine)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    provider = CallerOwnedProvider()
    resolver = CallerOwnedResolver()

    app = bootstrap.create_app(
        settings=valid_settings(database_readiness_timeout_seconds=1.25),
        model_provider=provider,
        actor_resolver=resolver,
    )

    assert engine_options == []
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))

    async with app.router.lifespan_context(app):
        service = get_agent_chat_service(request_for(app))
        assert service.__class__.__name__ == "AgentChatService"
        assert get_actor_resolver(request_for(app)) is resolver
        readiness_probe = get_readiness_probe(request_for(app))
        assert isinstance(readiness_probe, PostgresReadinessProbe)
        assert cast(object, readiness_probe.engine) is engine
        assert readiness_probe.timeout_seconds == 1.25
        assert len(engine_options) == 1
        assert engine.dispose_calls == 0

    assert engine.dispose_calls == 1
    assert provider.close_calls == 0
    assert resolver.close_calls == 0
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))


@pytest.mark.asyncio
async def test_lifespan_drains_readiness_operations_before_engine_dispose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    connections = [LifecycleReadinessConnection() for _ in range(2)]
    contexts = [
        LifecycleReadinessContext(connection, events, f"readiness-{index}")
        for index, connection in enumerate(connections, start=1)
    ]
    engine = LifecycleReadinessEngine(contexts, events)
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    provider = CallerOwnedProvider()
    resolver = CallerOwnedResolver()
    entered = asyncio.Event()
    leave_lifespan = asyncio.Event()
    api_cleared = asyncio.Event()
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)
        api_cleared.set()

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    app = bootstrap.create_app(
        settings=valid_settings(database_readiness_timeout_seconds=0.02),
        model_provider=provider,
        actor_resolver=resolver,
    )
    probe: PostgresReadinessProbe | None = None
    check_tasks: list[asyncio.Task[bool]] = []

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await leave_lifespan.wait()

    lifespan_task = asyncio.create_task(run_lifespan())
    try:
        await asyncio.wait_for(entered.wait(), timeout=0.5)
        probe = cast(PostgresReadinessProbe, get_readiness_probe(request_for(app)))
        check_tasks = [asyncio.create_task(probe.check()) for _ in connections]
        await asyncio.gather(
            *(asyncio.wait_for(connection.started.wait(), timeout=0.5)
              for connection in connections)
        )
        assert await asyncio.wait_for(asyncio.gather(*check_tasks), timeout=0.5) == [
            False,
            False,
        ]
        await asyncio.gather(
            *(asyncio.wait_for(context.release_started.wait(), timeout=0.5)
              for context in contexts)
        )
        assert len(probe._operations) == 2
        assert all(operation.cancelling() == 0 for operation in probe._operations)

        leave_lifespan.set()
        await asyncio.wait_for(api_cleared.wait(), timeout=0.5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(lifespan_task), timeout=0.05)

        assert events == ["api.clear"]
        assert engine.dispose_calls == 0
        with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
            get_readiness_probe(request_for(app))
        assert await probe.check() is False
        assert engine.connect_calls == 2

        contexts[0].allow_release.set()
        await asyncio.wait_for(contexts[0].release_completed.wait(), timeout=0.5)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.shield(lifespan_task), timeout=0.05)
        assert engine.dispose_calls == 0

        contexts[1].allow_release.set()
        await asyncio.wait_for(contexts[1].release_completed.wait(), timeout=0.5)
        await asyncio.wait_for(lifespan_task, timeout=0.5)
    finally:
        leave_lifespan.set()
        for context in contexts:
            context.allow_release.set()
        if check_tasks:
            await asyncio.gather(*check_tasks, return_exceptions=True)
        await asyncio.gather(lifespan_task, return_exceptions=True)
        close_tasks = [
            context.close_task
            for context in contexts
            if context.close_task is not None
        ]
        if close_tasks:
            await asyncio.gather(*close_tasks, return_exceptions=True)

    assert events == [
        "api.clear",
        "readiness-1.release",
        "readiness-2.release",
        "engine.dispose",
    ]
    assert probe is not None
    assert probe._operations == set()
    assert engine.dispose_calls == 1
    assert provider.close_calls == 0
    assert resolver.close_calls == 0
    assert pending_owned_cleanup_tasks() == []


@pytest.mark.asyncio
async def test_configured_lifespan_reuses_one_client_then_reentry_is_fresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engines: list[RecordingEngine] = []
    clients: list[RecordingClient] = []
    provider_clients: list[object] = []
    provider_options: list[OpenAIResponsesOptions] = []
    providers: list[CallerOwnedProvider] = []
    fake_factory = cast(async_sessionmaker[AsyncSession], object())

    def build_engine(options: object) -> RecordingEngine:
        del options
        engine = RecordingEngine(events, f"engine-{len(engines) + 1}")
        engines.append(engine)
        return engine

    def build_client() -> RecordingClient:
        client = RecordingClient(events, f"client-{len(clients) + 1}")
        clients.append(client)
        return client

    def build_provider(
        *,
        client: object,
        options: OpenAIResponsesOptions,
    ) -> CallerOwnedProvider:
        provider = CallerOwnedProvider()
        provider_clients.append(client)
        provider_options.append(options)
        providers.append(provider)
        return provider

    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    monkeypatch.setattr(bootstrap, "build_async_engine", build_engine)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", build_client)
    monkeypatch.setattr(bootstrap, "OpenAIResponsesModelProvider", build_provider)
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)

    app = bootstrap.create_openai_app(
        settings=valid_openai_settings(
            openai_max_output_tokens=2_048,
            openai_max_response_bytes=524_288,
        )
    )

    assert engines == []
    assert clients == []
    assert provider_clients == []

    async with app.router.lifespan_context(app):
        assert get_agent_chat_service(request_for(app)).__class__.__name__ == (
            "AgentChatService"
        )
        resolver = get_actor_resolver(request_for(app))
        assert isinstance(resolver, StaticActorResolver)
        readiness_probe = get_readiness_probe(request_for(app))
        assert isinstance(readiness_probe, PostgresReadinessProbe)
        assert cast(object, readiness_probe.engine) is engines[0]
        assert readiness_probe.timeout_seconds == 2.0
        assert provider_clients == [clients[0]]
        assert clients[0].close_calls == 0
        assert engines[0].dispose_calls == 0

    assert events == ["api.clear", "client-1.close", "engine-1.dispose"]
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))

    async with app.router.lifespan_context(app):
        assert provider_clients == [clients[0], clients[1]]
        assert engines[1] is not engines[0]
        assert clients[1] is not clients[0]
        readiness_probe = get_readiness_probe(request_for(app))
        assert isinstance(readiness_probe, PostgresReadinessProbe)
        assert cast(object, readiness_probe.engine) is engines[1]
        assert readiness_probe.timeout_seconds == 2.0

    assert events == [
        "api.clear",
        "client-1.close",
        "engine-1.dispose",
        "api.clear",
        "client-2.close",
        "engine-2.dispose",
    ]
    assert [engine.dispose_calls for engine in engines] == [1, 1]
    assert [client.close_calls for client in clients] == [1, 1]
    assert [provider.close_calls for provider in providers] == [0, 0]
    assert len(provider_options) == 2
    assert provider_options[0] is provider_options[1]
    options = provider_options[0]
    assert isinstance(options.api_key, SecretStr)
    assert options.api_key.get_secret_value() == OPENAI_KEY_SENTINEL
    assert options.model == "example-model"
    assert options.max_output_tokens == 2_048
    assert options.max_response_bytes == 524_288
    assert OPENAI_KEY_SENTINEL not in repr(options)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure_stage", "expected_events", "expected_client_closes"),
    (
        ("client", ["engine.dispose"], 0),
        ("provider", ["client.close", "engine.dispose"], 1),
        ("graph", ["client.close", "engine.dispose"], 1),
        (
            "install",
            ["api.clear", "client.close", "engine.dispose"],
            1,
        ),
    ),
)
async def test_configured_startup_failures_clean_owned_resources_in_reverse_order(
    monkeypatch: pytest.MonkeyPatch,
    failure_stage: str,
    expected_events: list[str],
    expected_client_closes: int,
) -> None:
    events: list[str] = []
    engine = RecordingEngine(events)
    client = RecordingClient(events)
    provider = CallerOwnedProvider()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    real_clear = clear_api_dependencies

    def build_client() -> RecordingClient:
        if failure_stage == "client":
            raise RuntimeError("client startup failed")
        return client

    def build_provider(
        *,
        client: object,
        options: OpenAIResponsesOptions,
    ) -> CallerOwnedProvider:
        del client, options
        if failure_stage == "provider":
            raise RuntimeError("provider startup failed")
        return provider

    def build_factory(built_engine: object) -> async_sessionmaker[AsyncSession]:
        del built_engine
        if failure_stage == "graph":
            raise RuntimeError("graph startup failed")
        return fake_factory

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    def install_then_maybe_fail(app: FastAPI, dependencies: ApiDependencies) -> None:
        install_api_dependencies(app, dependencies)
        if failure_stage == "install":
            raise RuntimeError("install startup failed")

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", build_client)
    monkeypatch.setattr(bootstrap, "OpenAIResponsesModelProvider", build_provider)
    monkeypatch.setattr(bootstrap, "build_session_factory", build_factory)
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    monkeypatch.setattr(bootstrap, "install_api_dependencies", install_then_maybe_fail)
    app = bootstrap.create_openai_app(settings=valid_openai_settings())

    with pytest.raises(RuntimeError, match=f"{failure_stage} startup failed"):
        async with app.router.lifespan_context(app):
            raise AssertionError("unreachable")

    assert events == expected_events
    assert engine.dispose_calls == 1
    assert client.close_calls == expected_client_closes
    assert provider.close_calls == 0
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))


@pytest.mark.asyncio
async def test_configured_lifespan_cancellation_cleans_in_reverse_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engine = RecordingEngine(events)
    client = RecordingClient(events)
    provider = CallerOwnedProvider()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    entered = asyncio.Event()
    never_complete = asyncio.Event()
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    def build_provider(
        *,
        client: object,
        options: OpenAIResponsesOptions,
    ) -> CallerOwnedProvider:
        del client, options
        return provider

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", lambda: client)
    monkeypatch.setattr(bootstrap, "OpenAIResponsesModelProvider", build_provider)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    app = bootstrap.create_openai_app(settings=valid_openai_settings())

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await never_complete.wait()

    task = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(entered.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert events == ["api.clear", "client.close", "engine.dispose"]
    assert client.close_calls == 1
    assert engine.dispose_calls == 1
    assert provider.close_calls == 0
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))


@pytest.mark.asyncio
async def test_cancellation_during_client_close_waits_for_all_owned_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engine = RecordingEngine(events)
    client = BlockingRecordingClient(events)
    provider = CallerOwnedProvider()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    entered = asyncio.Event()
    leave_lifespan = asyncio.Event()
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    def build_provider(
        *,
        client: object,
        options: OpenAIResponsesOptions,
    ) -> CallerOwnedProvider:
        del client, options
        return provider

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", lambda: client)
    monkeypatch.setattr(bootstrap, "OpenAIResponsesModelProvider", build_provider)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    app = bootstrap.create_openai_app(settings=valid_openai_settings())

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await leave_lifespan.wait()

    task = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    leave_lifespan.set()
    await asyncio.wait_for(client.started.wait(), timeout=2.0)
    assert events == ["api.clear"]
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))

    task.cancel("first cleanup cancellation")
    await asyncio.sleep(0)
    cancellation_waited_for_close = not task.done()
    task.cancel("second cleanup cancellation")
    await asyncio.sleep(0)
    repeated_cancellation_waited_for_close = not task.done()
    client.release.set()
    with pytest.raises(asyncio.CancelledError) as captured:
        await asyncio.wait_for(task, timeout=2.0)
    await asyncio.sleep(0)

    assert cancellation_waited_for_close
    assert repeated_cancellation_waited_for_close
    assert captured.value.args == ("first cleanup cancellation",)
    assert task.cancelling() == 2
    assert events == ["api.clear", "client.close", "engine.dispose"]
    assert client.close_calls == 1
    assert client.completed_calls == 1
    assert client.active_calls == 0
    assert engine.dispose_calls == 1
    assert provider.close_calls == 0
    assert pending_owned_cleanup_tasks() == []


@pytest.mark.asyncio
async def test_cleanup_failure_after_cancellation_wins_and_stack_continues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engine = RecordingEngine(events)
    client = BlockingFailingRecordingClient(events)
    provider = CallerOwnedProvider()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    entered = asyncio.Event()
    leave_lifespan = asyncio.Event()
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    def build_provider(
        *,
        client: object,
        options: OpenAIResponsesOptions,
    ) -> CallerOwnedProvider:
        del client, options
        return provider

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", lambda: client)
    monkeypatch.setattr(bootstrap, "OpenAIResponsesModelProvider", build_provider)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    app = bootstrap.create_openai_app(settings=valid_openai_settings())

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await leave_lifespan.wait()

    task = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    leave_lifespan.set()
    await asyncio.wait_for(client.started.wait(), timeout=2.0)
    task.cancel()
    await asyncio.sleep(0)
    cancellation_waited_for_close = not task.done()
    client.release.set()

    with pytest.raises(
        RuntimeError,
        match="client cleanup failed after cancellation",
    ) as captured:
        await asyncio.wait_for(task, timeout=2.0)
    await asyncio.sleep(0)

    assert cancellation_waited_for_close
    original_context = captured.value.__context__
    assert isinstance(original_context, ValueError)
    assert str(original_context) == "original cleanup context"
    assert isinstance(original_context.__context__, asyncio.CancelledError)
    assert events == ["api.clear", "client.close", "engine.dispose"]
    assert client.close_calls == 1
    assert client.completed_calls == 1
    assert client.active_calls == 0
    assert engine.dispose_calls == 1
    assert provider.close_calls == 0
    assert pending_owned_cleanup_tasks() == []


@pytest.mark.asyncio
async def test_cancellation_during_engine_dispose_waits_then_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engine = BlockingRecordingEngine(events)
    client = RecordingClient(events)
    provider = CallerOwnedProvider()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    entered = asyncio.Event()
    leave_lifespan = asyncio.Event()
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    def build_provider(
        *,
        client: object,
        options: OpenAIResponsesOptions,
    ) -> CallerOwnedProvider:
        del client, options
        return provider

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", lambda: client)
    monkeypatch.setattr(bootstrap, "OpenAIResponsesModelProvider", build_provider)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    app = bootstrap.create_openai_app(settings=valid_openai_settings())

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await leave_lifespan.wait()

    task = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    leave_lifespan.set()
    await asyncio.wait_for(engine.started.wait(), timeout=2.0)
    assert events == ["api.clear", "client.close"]

    task.cancel()
    await asyncio.sleep(0)
    cancellation_waited_for_dispose = not task.done()
    engine.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2.0)
    await asyncio.sleep(0)

    assert cancellation_waited_for_dispose
    assert events == ["api.clear", "client.close", "engine.dispose"]
    assert client.close_calls == 1
    assert engine.dispose_calls == 1
    assert engine.completed_calls == 1
    assert engine.active_calls == 0
    assert provider.close_calls == 0
    assert pending_owned_cleanup_tasks() == []


@pytest.mark.asyncio
async def test_injected_engine_cleanup_is_protected_from_new_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engine = BlockingRecordingEngine(events)
    provider = CallerOwnedProvider()
    resolver = CallerOwnedResolver()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    entered = asyncio.Event()
    leave_lifespan = asyncio.Event()
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    app = bootstrap.create_app(
        settings=valid_settings(),
        model_provider=provider,
        actor_resolver=resolver,
    )

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await leave_lifespan.wait()

    task = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    leave_lifespan.set()
    await asyncio.wait_for(engine.started.wait(), timeout=2.0)
    assert events == ["api.clear"]

    task.cancel()
    await asyncio.sleep(0)
    cancellation_waited_for_dispose = not task.done()
    engine.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2.0)
    await asyncio.sleep(0)

    assert cancellation_waited_for_dispose
    assert events == ["api.clear", "engine.dispose"]
    assert engine.dispose_calls == 1
    assert engine.completed_calls == 1
    assert engine.active_calls == 0
    assert provider.close_calls == 0
    assert resolver.close_calls == 0
    assert pending_owned_cleanup_tasks() == []


@pytest.mark.asyncio
async def test_client_cleanup_failure_propagates_after_engine_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engine = RecordingEngine(events)
    client = FailingRecordingClient(events)
    provider = CallerOwnedProvider()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    def build_provider(
        *,
        client: object,
        options: OpenAIResponsesOptions,
    ) -> CallerOwnedProvider:
        del client, options
        return provider

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", lambda: client)
    monkeypatch.setattr(bootstrap, "OpenAIResponsesModelProvider", build_provider)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    app = bootstrap.create_openai_app(settings=valid_openai_settings())

    with pytest.raises(RuntimeError, match="client cleanup failed"):
        async with app.router.lifespan_context(app):
            pass

    assert events == ["api.clear", "client.close", "engine.dispose"]
    assert client.close_calls == 1
    assert engine.dispose_calls == 1
    assert provider.close_calls == 0
    assert pending_owned_cleanup_tasks() == []
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))


@pytest.mark.asyncio
async def test_injected_partial_install_failure_clears_state_and_disposes_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    engine = RecordingEngine(events)
    provider = CallerOwnedProvider()
    resolver = CallerOwnedResolver()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    real_clear = clear_api_dependencies

    def record_clear(app: FastAPI) -> None:
        events.append("api.clear")
        real_clear(app)

    def install_then_fail(app: FastAPI, dependencies: ApiDependencies) -> None:
        install_api_dependencies(app, dependencies)
        raise RuntimeError("partial dependency install failed")

    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    monkeypatch.setattr(bootstrap, "clear_api_dependencies", record_clear)
    monkeypatch.setattr(bootstrap, "install_api_dependencies", install_then_fail)
    app = bootstrap.create_app(
        settings=valid_settings(),
        model_provider=provider,
        actor_resolver=resolver,
    )

    with pytest.raises(RuntimeError, match="partial dependency install failed"):
        async with app.router.lifespan_context(app):
            raise AssertionError("unreachable")

    assert events == ["api.clear", "engine.dispose"]
    assert engine.dispose_calls == 1
    assert provider.close_calls == 0
    assert resolver.close_calls == 0
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))


@pytest.mark.asyncio
async def test_graph_construction_failure_after_engine_creation_disposes_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = RecordingEngine()
    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)

    def fail_session_factory(built_engine: object) -> object:
        del built_engine
        raise RuntimeError("sensitive startup detail")

    monkeypatch.setattr(bootstrap, "build_session_factory", fail_session_factory)
    app = bootstrap.create_app(
        settings=valid_settings(),
        model_provider=CallerOwnedProvider(),
    )

    with pytest.raises(RuntimeError, match="sensitive startup detail"):
        async with app.router.lifespan_context(app):
            raise AssertionError("unreachable")

    assert engine.dispose_calls == 1


@pytest.mark.asyncio
async def test_cancellation_after_engine_creation_disposes_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = RecordingEngine()
    fake_factory = cast(async_sessionmaker[AsyncSession], object())
    entered = asyncio.Event()
    never_complete = asyncio.Event()
    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(
        bootstrap,
        "build_session_factory",
        lambda built_engine: fake_factory,
    )
    app = bootstrap.create_app(
        settings=valid_settings(),
        model_provider=CallerOwnedProvider(),
    )

    async def run_lifespan() -> None:
        async with app.router.lifespan_context(app):
            entered.set()
            await never_complete.wait()

    task = asyncio.create_task(run_lifespan())
    await asyncio.wait_for(entered.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert engine.dispose_calls == 1
    with pytest.raises(RuntimeError, match="API dependencies are not initialized"):
        get_agent_chat_service(request_for(app))


def test_bootstrap_module_has_no_module_level_app() -> None:
    assert not hasattr(bootstrap, "app")
