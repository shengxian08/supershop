import asyncio
import json
import logging
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr, ValidationError

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.core.settings import Settings
from ecommerce_agent.demo.fixtures import DEMO_CUSTOMER, DEMO_SUBJECT, DEMO_TENANT_A
from ecommerce_agent.observability.logging import JsonFormatter
from tests.test_production_bootstrap import production_settings


@pytest.fixture
def static_root(tmp_path: Path) -> Path:
    root = tmp_path / "dist"
    root.mkdir()
    (root / "index.html").write_text('<html><script src="/assets/app.js"></script></html>')
    (root / "assets").mkdir()
    (root / "assets/app.js").write_text("console.log('demo')")
    (root / "assets/app.css").write_text("body {color: black}")
    (tmp_path / "private.txt").write_text("private-static-sentinel")
    return root


def demo_settings(root: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "development",
        "database_url": SecretStr("postgresql+asyncpg://user:password@db/app"),
        "demo_static_dir": str(root),
    }
    values.update(overrides)
    return Settings.model_validate(values)


def create_demo(settings: Settings) -> FastAPI:
    factory = getattr(bootstrap, "create_demo_app", None)
    assert callable(factory), "bootstrap must provide the independent Demo factory"
    return factory(settings=settings)  # type: ignore[no-any-return]


def test_demo_settings_defaults_and_strict_values() -> None:
    settings = Settings()
    for field in (
        "demo_provider",
        "demo_tenant_id",
        "demo_customer_id",
        "demo_subject",
        "demo_static_dir",
    ):
        assert hasattr(settings, field), f"missing {field}"
        assert getattr(settings, field) is None
    assert Settings(environment="demo").environment.value == "demo"  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("demo_provider", "mock"),
        ("demo_provider", "OPENAI"),
        ("demo_provider", True),
        ("demo_subject", "  "),
        ("demo_subject", "x" * 257),
        ("demo_subject", 123),
        ("demo_static_dir", "  "),
        ("demo_static_dir", "x" * 4097),
        ("demo_static_dir", "https://remote.example/static"),
        ("demo_static_dir", "\\\\remote\\share"),
        ("demo_static_dir", "bad\0path"),
    ],
)
def test_invalid_demo_settings_fail_closed(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("demo_provider", "deterministic"),
        ("demo_tenant_id", DEMO_TENANT_A),
        ("demo_customer_id", DEMO_CUSTOMER),
        ("demo_subject", "demo"),
        ("demo_static_dir", "frontend/dist"),
    ],
)
def test_every_demo_setting_is_rejected_in_production(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        production_settings(**{field: value})


@pytest.mark.parametrize("environment", ["production", "testing"])
def test_demo_environment_rejection(static_root: Path, environment: str) -> None:
    settings = (
        production_settings()
        if environment == "production"
        else Settings(
            environment="testing",  # type: ignore[arg-type]
        )
    )
    with pytest.raises(bootstrap.BootstrapConfigurationError):
        create_demo(settings)


def test_app_env_production_independently_rejects_demo(
    static_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "production")
    with pytest.raises(bootstrap.BootstrapConfigurationError):
        create_demo(demo_settings(static_root, environment="demo"))


@pytest.mark.parametrize("missing", ["openai_api_key", "openai_model"])
def test_real_mode_requires_key_and_model(static_root: Path, missing: str) -> None:
    values: dict[str, object] = {
        "demo_provider": "openai",
        "openai_api_key": SecretStr("test-key"),
        "openai_model": "test-model",
        missing: None,
    }
    with pytest.raises(bootstrap.BootstrapConfigurationError):
        create_demo(demo_settings(static_root, **values))


@pytest.mark.parametrize(
    "overrides",
    [
        {"agent_max_answer_bytes": 32769},
        {"telemetry_otlp_endpoint": "https://collector.example/traces"},
    ],
)
def test_demo_rejects_storage_overflow_and_offline_export(
    static_root: Path,
    overrides: dict[str, object],
) -> None:
    with pytest.raises(bootstrap.BootstrapConfigurationError):
        create_demo(demo_settings(static_root, **overrides))


def test_missing_static_root_or_index_fails_safely(tmp_path: Path) -> None:
    for path in (tmp_path / "private-static-sentinel", tmp_path):
        with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
            create_demo(demo_settings(path))
        assert captured.value.__context__ is None
        assert "private-static-sentinel" not in str(captured.value)


class DemoHarness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, failure: str = "") -> None:
        self.failure = failure
        self.created: list[tuple[str, object]] = []
        self.closed: list[tuple[str, object]] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        for attribute, name in (
            ("build_async_engine", "engine"),
            ("_build_openai_http_client", "model"),
            ("_build_otlp_http_client", "otlp"),
            ("OtelTelemetry", "telemetry"),
            ("PostgresReadinessProbe", "probe"),
        ):
            monkeypatch.setattr(bootstrap, attribute, self.factory(name))
        monkeypatch.setattr(bootstrap, "ensure_recovery_released", AsyncMock())
        monkeypatch.setattr(bootstrap, "build_session_factory", lambda engine: object())
        monkeypatch.setattr(bootstrap, "SafeOtlpHttpExporter", lambda **kwargs: object())
        monkeypatch.setattr(bootstrap, "PostgresSessionStore", self.store)
        monkeypatch.setattr(bootstrap, "_build_jwks_http_client", self.forbidden)
        if failure in {"provider", "compose", "install"}:
            attribute = {
                "provider": "OpenAIResponsesModelProvider",
                "compose": "_compose_api_dependencies",
                "install": "install_api_dependencies",
            }[failure]

            def fail(*args: object, **kwargs: object) -> None:
                raise RuntimeError("private-composition-sentinel")

            monkeypatch.setattr(bootstrap, attribute, fail)

    def forbidden(self, *args: object, **kwargs: object) -> None:
        pytest.fail("Demo must never construct JWKS or scan other sessions")

    def store(self, *args: object, **kwargs: object) -> object:
        if self.failure == "store":
            raise RuntimeError("private-store-sentinel")
        return self

    async def interrupt_expired_runs(self, *, limit: int) -> int:
        assert limit == 32
        return 0

    async def claim_next(self) -> None:
        return None

    get_request_input = forbidden
    get_request_result = forbidden
    update_claim_progress = forbidden

    def factory(self, name: str) -> Callable[..., Any]:
        def construct(*args: object, **kwargs: object) -> object:
            if self.failure == name:
                raise RuntimeError("private-constructor-sentinel")
            harness = self

            class Resource:
                async def check(self) -> bool:
                    if harness.failure == "ready":
                        return False
                    if harness.failure == "cancel_startup":
                        harness.entered.set()
                        await harness.release.wait()
                    return True

                async def aclose(self) -> None:
                    if name == "probe" and harness.failure == "cancel_close":
                        harness.entered.set()
                        await harness.release.wait()
                    harness.closed.append((name, self))
                    if name == "probe" and harness.failure == "close":
                        raise RuntimeError("private-close-sentinel")

                dispose = aclose

                def close(self) -> None:
                    harness.closed.append((name, self))

            resource = Resource()
            self.created.append((name, resource))
            return resource

        return construct


@pytest.mark.asyncio
async def test_demo_real_composition_fresh_lifetimes_and_offline_clients_absent(
    static_root: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = DemoHarness(monkeypatch)
    app = create_demo(
        demo_settings(
            static_root,
            openai_api_key=SecretStr("unused"),
            openai_model="unused",
            auth_jwks_url="https://unused.example/jwks",
            demo_subject="demo-custom-subject",
        )
    )
    assert harness.created == []
    rounds: list[object] = []
    for _ in range(2):
        async with app.router.lifespan_context(app):
            dependencies = app.state.ecommerce_agent_api_dependencies
            rounds.append(dependencies)
            assert dependencies.persistent_chat_service is not None
            assert dependencies.actor_resolver.actor.subject == "demo-custom-subject"
            assert dependencies.actor_resolver.actor.tenant_id == DEMO_TENANT_A
            assert dependencies.actor_resolver.actor.customer_id == DEMO_CUSTOMER
        assert not hasattr(app.state, "ecommerce_agent_api_dependencies")
    assert rounds[0] is not rounds[1]
    assert [name for name, _ in harness.created] == ["engine", "telemetry", "probe"] * 2
    assert harness.closed[:3] == list(reversed(harness.created[:3]))
    assert harness.closed[3:] == list(reversed(harness.created[3:]))
    assert len({id(resource) for _, resource in harness.created}) == 6


@pytest.mark.parametrize(
    "failure",
    [
        "engine",
        "model",
        "otlp",
        "telemetry",
        "probe",
        "store",
        "ready",
        "close",
        "body",
        "provider",
        "compose",
        "install",
    ],
)
@pytest.mark.asyncio
async def test_demo_failures_close_reverse_and_strip_exception_context(
    static_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    harness = DemoHarness(monkeypatch, failure)
    app = create_demo(
        demo_settings(
            static_root,
            demo_provider="openai",
            openai_api_key=SecretStr("test"),
            openai_model="test",
            telemetry_otlp_endpoint="https://collector.example/traces",
        )
    )
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        async with app.router.lifespan_context(app):
            if failure == "body":
                raise RuntimeError("private-body-sentinel")
    assert harness.closed == list(reversed(harness.created))
    assert captured.value.__context__ is None and captured.value.__cause__ is None
    assert "private-" not in "".join(traceback.format_exception(captured.value))
    assert not hasattr(app.state, "ecommerce_agent_api_dependencies")


@pytest.mark.parametrize("failure", ["cancel_startup", "cancel_close"])
@pytest.mark.asyncio
async def test_demo_cancellation_drains_owned_resources(
    static_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    harness = DemoHarness(monkeypatch, failure)
    app = create_demo(demo_settings(static_root))

    async def enter() -> None:
        async with app.router.lifespan_context(app):
            pass

    task = asyncio.create_task(enter())
    await asyncio.wait_for(harness.entered.wait(), 2)
    task.cancel()
    if failure == "cancel_close":
        harness.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert harness.closed == list(reversed(harness.created))
    assert not hasattr(app.state, "ecommerce_agent_api_dependencies")
    assert not any(t.get_name() == "ecommerce-agent-owned-cleanup" for t in asyncio.all_tasks())


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["deterministic", "openai"])
async def test_demo_config_and_static_delivery_are_closed_and_same_origin(
    static_root: Path,
    provider: str,
) -> None:
    app = create_demo(
        demo_settings(
            static_root,
            demo_provider=provider,
            openai_api_key=SecretStr("private-key-sentinel"),
            openai_model="private-model-sentinel",
        )
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as c:
        config = await c.get("/demo/config")
        assert config.status_code == 200
        body = config.json()
        assert set(body) == {"environment", "provider", "deterministic", "notice"}
        assert body["environment"] == "development"
        assert body["provider"] == provider
        assert body["deterministic"] is (provider == "deterministic")
        assert "private-" not in config.text and DEMO_SUBJECT not in config.text
        assert config.headers["cache-control"] == "no-store"
        for path, mime in [
            ("/", "text/html"),
            ("/assets/app.js", "javascript"),
            ("/assets/app.css", "text/css"),
        ]:
            response = await c.get(path)
            assert response.status_code == 200
            assert mime in response.headers["content-type"]
            assert "connect-src 'self'" in response.headers["content-security-policy"]
            assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["referrer-policy"] == "no-referrer"
            assert "access-control-allow-origin" not in response.headers
        for path in (
            "/agent/missing",
            "/health/missing",
            "/metrics/missing",
            "/demo/missing",
            "/missing",
            "/assets/%2e%2e/%2e%2e/private.txt",
        ):
            response = await c.get(path)
            assert response.status_code == 404
            assert "private-static-sentinel" not in response.text
            assert response.headers["cache-control"] == "no-store"
        production = bootstrap.create_production_app(settings=production_settings())
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(production),
            base_url="http://production",
        ) as prod:
            for path in ("/", "/demo/config", "/assets/app.js"):
                assert (await prod.get(path)).status_code == 404


def test_demo_logging_event_is_fixed_and_mode_is_allowlisted() -> None:
    formatter = JsonFormatter(production_safe=True)
    for mode in ("deterministic", "openai", "private-mode-sentinel"):
        record = logging.LogRecord(
            "private-logger", logging.INFO, "", 0, "demo_mode_started", (), None
        )
        record.mode = mode
        record.database_url = "private-database-sentinel"
        formatted = formatter.format(record)
        data = json.loads(formatted)
        assert data["event"] == "demo_mode_started"
        assert data.get("mode") == (mode if mode != "private-mode-sentinel" else None)
        assert "private-" not in formatted


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({}, 1_000_000_000),
        ({"agent_owner_daily_tokens": 30_000_000}, 30_000_000),
        ({"demo_provider": "openai"}, 30_000_000),
    ],
)
def test_demo_conservative_budget_default_preserves_operator_override(
    static_root: Path, overrides: dict[str, object], expected: int
) -> None:
    settings = demo_settings(static_root, **overrides)
    assert bootstrap._resource_limits(settings, demo=True).owner_daily_tokens == expected
    assert (
        bootstrap._resource_limits(settings).owner_daily_tokens == settings.agent_owner_daily_tokens
    )
