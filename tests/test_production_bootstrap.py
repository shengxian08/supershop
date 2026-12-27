import importlib
import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.core.settings import AppEnvironment, Settings


def production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": AppEnvironment.PRODUCTION,
        "database_url": SecretStr("postgresql+asyncpg://user:password@db/app"),
        "openai_api_key": SecretStr("test-key"),
        "openai_model": "gpt-test",
        "auth_issuer": "https://issuer.example.test",
        "auth_audience": "ecommerce-agent",
        "auth_jwks_url": "https://issuer.example.test/jwks",
    }
    values.update(overrides)
    return Settings.model_validate(values)


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("database_url", None, "Database URL is required."),
        ("openai_api_key", None, "OpenAI API key is required."),
        ("openai_model", None, "OpenAI model is required."),
        ("auth_issuer", None, "OIDC configuration is required."),
        ("auth_audience", None, "OIDC configuration is required."),
        ("auth_jwks_url", None, "OIDC configuration is required."),
    ],
)
def test_production_factory_fails_closed_for_required_configuration(
    field: str, value: object, message: str,
) -> None:
    with pytest.raises(bootstrap.BootstrapConfigurationError, match=message):
        bootstrap.create_production_app(settings=production_settings(**{field: value}))


def test_production_factory_requires_production_environment() -> None:
    with pytest.raises(
        bootstrap.BootstrapConfigurationError,
        match=re.escape("Production entrypoint requires production environment."),
    ):
        bootstrap.create_production_app(
            settings=production_settings(environment=AppEnvironment.DEVELOPMENT)
        )


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "auth_max_subject_length",
            257,
            "Production subject length exceeds persistent session storage bounds.",
        ),
        (
            "agent_max_answer_bytes",
            32_769,
            "Production answer size exceeds persistent conversation storage bounds.",
        ),
    ],
)
def test_production_factory_rejects_configuration_that_exceeds_persistent_bounds(
    field: str, value: int, message: str,
) -> None:
    with pytest.raises(bootstrap.BootstrapConfigurationError, match=message):
        bootstrap.create_production_app(settings=production_settings(**{field: value}))


@pytest.mark.parametrize(
    "field",
    ["development_tenant_id", "development_customer_id"],
)
def test_production_factory_rejects_development_static_identity_settings(field: str) -> None:
    with pytest.raises(
        bootstrap.BootstrapConfigurationError,
        match=re.escape(
            "Development static identity settings are not allowed in production."
        ),
    ):
        bootstrap.create_production_app(
            settings=production_settings(**{field: UUID("00000000-0000-0000-0000-000000000001")})
        )


def test_production_factory_does_not_construct_resources_before_lifespan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    def unexpected(name: str) -> Callable[..., object]:
        def build(*args: object, **kwargs: object) -> object:
            del args, kwargs
            constructed.append(name)
            raise AssertionError(f"{name} must be created by lifespan")

        return build

    monkeypatch.setattr(bootstrap, "build_async_engine", unexpected("engine"))
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", unexpected("model_client"))
    monkeypatch.setattr(bootstrap, "_build_jwks_http_client", unexpected("jwks_client"))
    monkeypatch.setattr(bootstrap, "_build_otlp_http_client", unexpected("otlp_client"))
    monkeypatch.setattr(bootstrap, "PostgresSessionStore", unexpected("store"), raising=False)
    monkeypatch.setattr(bootstrap, "OtelTelemetry", unexpected("telemetry"), raising=False)

    app = bootstrap.create_production_app(settings=production_settings())

    assert isinstance(app, FastAPI)
    assert constructed == []


@pytest.mark.asyncio
async def test_production_lifespan_owns_resources_and_installs_persistent_dependencies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []

    class Engine:
        async def dispose(self) -> None:
            events.append("engine.close")

    class AsyncClient:
        async def aclose(self) -> None:
            events.append("async_client.close")

    class Probe:
        async def aclose(self) -> None:
            events.append("probe.close")

    class Telemetry:
        @contextmanager
        def span(self, name: object) -> Iterator[object]:
            del name
            yield object()

        def record_background_event(self, worker: object, slot: int, event: object) -> None:
            del worker, slot
            events.append(f"worker.{event}")

        async def aclose(self) -> None:
            events.append("telemetry.close")

    class OtlpClient:
        def close(self) -> None:
            events.append("otlp_client.close")

    engine = Engine()
    client_options: list[dict[str, object]] = []

    def create_otlp_client() -> OtlpClient:
        client_options.append({"configured": True})
        return OtlpClient()
    monkeypatch.setattr(bootstrap, "build_async_engine", lambda options: engine)
    monkeypatch.setattr(bootstrap, "ensure_recovery_released", AsyncMock())
    monkeypatch.setattr(bootstrap, "build_session_factory", lambda created: object())
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", lambda: AsyncClient())
    monkeypatch.setattr(
        bootstrap,
        "_build_jwks_http_client",
        lambda timeout_seconds: AsyncClient(),
    )
    monkeypatch.setattr(
        bootstrap,
        "_build_otlp_http_client",
        create_otlp_client,
    )
    monkeypatch.setattr(bootstrap, "PostgresReadinessProbe", lambda **kwargs: Probe())
    class Store:
        async def claim_next(self) -> None:
            return None

        async def unused(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("No durable request was submitted")

        get_request_input = unused
        get_request_result = unused
        update_claim_progress = unused

        async def interrupt_expired_runs(self, *, limit: int) -> int:
            assert limit in {32, 1_000}
            return 0

    monkeypatch.setattr(
        bootstrap,
        "PostgresSessionStore",
        lambda *args, **kwargs: Store(),
        raising=False,
    )
    monkeypatch.setattr(bootstrap, "OtelTelemetry", lambda **kwargs: Telemetry(), raising=False)
    class Verifier:
        async def aclose(self) -> None:
            events.append("verifier.close")

    monkeypatch.setattr(bootstrap, "JwtTokenVerifier", lambda **kwargs: Verifier(), raising=False)
    monkeypatch.setattr(
        bootstrap,
        "BearerActorResolver",
        lambda verifier, max_token_bytes: object(),
        raising=False,
    )

    app = bootstrap.create_production_app(
        settings=production_settings(
            telemetry_otlp_endpoint="https://otel.example.test/v1/traces"
        )
    )
    async with app.router.lifespan_context(app):
        dependencies = app.state.ecommerce_agent_api_dependencies
        assert dependencies.persistent_chat_service is not None
        assert dependencies.agent_chat_service is not None
        assert dependencies.actor_resolver is not None

    assert "engine.close" in events
    assert events.count("async_client.close") == 2
    assert events.index("telemetry.close") < events.index("engine.close")
    assert events.index("telemetry.close") < events.index("otlp_client.close")
    assert max(i for i, event in enumerate(events) if event == "worker.disabled") < events.index(
        "telemetry.close"
    )
    assert client_options == [{"configured": True}]
    assert not hasattr(app.state, "ecommerce_agent_api_dependencies")

    async with app.router.lifespan_context(app):
        dependencies = app.state.ecommerce_agent_api_dependencies
        assert dependencies.persistent_chat_service is not None

    assert events.count("engine.close") == 2
    assert events.count("telemetry.close") == 2
    assert events.count("otlp_client.close") == 2
    assert events.count("async_client.close") == 4
    assert client_options == [{"configured": True}, {"configured": True}]


def test_telemetry_and_session_timeout_settings_are_bounded() -> None:
    minimum = production_settings(session_database_timeout_seconds=0.001)
    maximum = production_settings(session_database_timeout_seconds=60)
    endpoint = "https://otel.example.test/v1/traces"
    traced = production_settings(telemetry_otlp_endpoint=endpoint)
    assert minimum.session_database_timeout_seconds == 0.001
    assert maximum.session_database_timeout_seconds == 60
    assert traced.telemetry_otlp_endpoint == endpoint

    for value in (0, 60.001, float("inf"), True):
        with pytest.raises(ValidationError):
            production_settings(session_database_timeout_seconds=value)
    for endpoint in (
        "http://otel.example.test",
        "https://user@otel.example.test",
        "https://otel.example.test/path?query=true",
        "https://otel.example.test/path#fragment",
    ):
        with pytest.raises(ValidationError):
            production_settings(telemetry_otlp_endpoint=endpoint)


def test_production_module_import_has_no_module_level_app() -> None:
    module = importlib.import_module("ecommerce_agent.entrypoints.production")
    assert not hasattr(module, "app")
