import asyncio
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import SQLAlchemyError

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.dependencies import ApiDependencies
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from tests.test_production_bootstrap import production_settings


@pytest.mark.parametrize("field", ["auth_jwks_url", "telemetry_otlp_endpoint"])
def test_url_parser_errors_cannot_reflect_private_configuration(field: str) -> None:
    with pytest.raises(ValidationError) as captured:
        production_settings(**{field: "https://[private-endpoint-sentinel]/v1/traces"})
    assert "private-endpoint-sentinel" not in str(captured.value)


@pytest.mark.asyncio
async def test_real_engine_constructor_failure_has_no_sensitive_exception_chain() -> None:
    app = bootstrap.create_production_app(
        settings=production_settings(
            database_url=SecretStr(
                "postgresql+asyncpg://user:password@127.0.0.1:1/app"
                "?prepared_statement_cache_size=private-db-sentinel"
            )
        )
    )
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        async with app.router.lifespan_context(app):
            pytest.fail("invalid engine configuration must fail before serving")
    assert captured.value.__context__ is None and captured.value.__cause__ is None
    assert "private-db-sentinel" not in "".join(traceback.format_exception(captured.value))


class LifecycleHarness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
        self.failure = failure
        self.created: list[str] = []
        self.closed: list[str] = []
        self.injected_failures: list[str] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        for attribute, name in (
            ("build_async_engine", "engine"),
            ("_build_openai_http_client", "model"),
            ("_build_jwks_http_client", "jwks"),
            ("_build_otlp_http_client", "otlp"),
            ("OtelTelemetry", "telemetry"),
            ("PostgresReadinessProbe", "probe"),
            ("JwtTokenVerifier", "verifier"),
        ):
            monkeypatch.setattr(bootstrap, attribute, self.factory(name))
        monkeypatch.setattr(bootstrap, "ensure_recovery_released", AsyncMock())
        monkeypatch.setattr(bootstrap, "build_session_factory", lambda engine: object())
        monkeypatch.setattr(bootstrap, "SafeOtlpHttpExporter", lambda **kwargs: object())
        monkeypatch.setattr(bootstrap, "PostgresSessionStore", lambda *args, **kwargs: self)
        monkeypatch.setattr(
            bootstrap,
            "_compose_api_dependencies",
            lambda **kwargs: ApiDependencies(
                agent_chat_service=Mock(spec=AgentChatService),
                actor_resolver=kwargs["actor_resolver"],
                readiness_probe=kwargs["readiness_probe"],
            ),
        )
        monkeypatch.setattr(bootstrap, "install_api_dependencies", lambda *args: None)

    def factory(self, name: str):  # type: ignore[no-untyped-def]
        def create(*args: object, **kwargs: object) -> object:
            if self.failure == name:
                self.injected_failures.append(name)
                raise RuntimeError("private-constructor-sentinel")
            self.created.append(name)
            harness = self

            class Resource:
                async def aclose(self) -> None:
                    if harness.failure == "cancel_close" and name == "verifier":
                        harness.entered.set()
                        await harness.release.wait()
                    harness.closed.append(name)
                    if harness.failure == "close" and name == "verifier":
                        harness.injected_failures.append("close")
                        raise RuntimeError("private-cleanup-sentinel")

                dispose = aclose

                def close(self) -> None:
                    harness.closed.append(name)

                @contextmanager
                def span(self, name: object) -> Iterator[None]:
                    yield

                def record_background_event(self, *args: object) -> None:
                    pass

                def record_worker_event(self, *args: object) -> None:
                    pass

            return Resource()

        return create

    async def interrupt_expired_runs(self, *, limit: int) -> int:
        if self.failure == "scan":
            self.injected_failures.append("scan")
            raise RuntimeError("private-scan-sentinel")
        if self.failure == "cancel_startup":
            self.entered.set()
            await self.release.wait()
        return 0


@pytest.mark.parametrize(
    "failure",
    [
        "engine",
        "model",
        "jwks",
        "otlp",
        "telemetry",
        "probe",
        "verifier",
        "scan",
        "close",
    ],
)
@pytest.mark.asyncio
async def test_production_failure_sanitizes_and_closes_every_created_resource(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    harness = LifecycleHarness(monkeypatch, failure)
    app = bootstrap.create_production_app(
        settings=production_settings(
            telemetry_otlp_endpoint="https://collector.example.test/v1/traces",
        )
    )
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        async with app.router.lifespan_context(app):
            assert failure == "close"
    assert harness.closed == list(reversed(harness.created))
    assert harness.injected_failures == [failure]
    assert captured.value.__context__ is None and captured.value.__cause__ is None
    assert "private-" not in "".join(traceback.format_exception(captured.value))
    assert not any(
        task.get_name() == "ecommerce-agent-owned-cleanup" for task in asyncio.all_tasks()
    )


@pytest.mark.parametrize("failure", ["cancel_startup", "cancel_close"])
@pytest.mark.asyncio
async def test_production_cancellation_drains_owned_cleanup(
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    harness = LifecycleHarness(monkeypatch, failure)
    app = bootstrap.create_production_app(
        settings=production_settings(
            telemetry_otlp_endpoint="https://collector.example.test/v1/traces",
        )
    )

    async def enter() -> None:
        async with app.router.lifespan_context(app):
            pass

    task = asyncio.create_task(enter())
    await asyncio.wait_for(harness.entered.wait(), timeout=2)
    task.cancel()
    if failure == "cancel_close":
        # The cancellation cannot cancel the resource-owned close coroutine.
        assert not task.done()
        harness.release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert harness.closed == list(reversed(harness.created))
    assert not any(
        item.get_name() == "ecommerce-agent-owned-cleanup" for item in asyncio.all_tasks()
    )


@pytest.mark.asyncio
async def test_production_lifespan_body_failure_has_no_context_after_yield(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = LifecycleHarness(monkeypatch, "none")
    app = bootstrap.create_production_app(
        settings=production_settings(
            telemetry_otlp_endpoint="https://collector.example.test/v1/traces",
        )
    )
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        async with app.router.lifespan_context(app):
            raise RuntimeError("private-lifespan-body-sentinel")
    assert harness.closed == list(reversed(harness.created))
    assert captured.value.__context__ is None and captured.value.__cause__ is None
    assert "private-lifespan-body-sentinel" not in "".join(
        traceback.format_exception(captured.value)
    )


@pytest.mark.parametrize(("failure", "stage"), [
    ("engine", "engine"), ("model", "model_client"), ("jwks", "jwks_client"),
    ("otlp", "telemetry_client"), ("telemetry", "telemetry"), ("probe", "readiness"),
    ("verifier", "identity"), ("scan", "run_recovery"), ("close", "shutdown"),
])
@pytest.mark.asyncio
async def test_lifecycle_failure_retains_only_static_stage_and_error_category(
    monkeypatch: pytest.MonkeyPatch, failure: str, stage: str,
) -> None:
    harness = LifecycleHarness(monkeypatch, failure)
    app = bootstrap.create_production_app(settings=production_settings(
        telemetry_otlp_endpoint="https://collector.example.test/v1/traces",
    ))
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        async with app.router.lifespan_context(app):
            assert failure == "close"
    assert captured.value.__notes__ == [
        f"lifecycle_stage={stage}; failure_category=unexpected",
    ]
    assert captured.value.__context__ is captured.value.__cause__ is None
    assert "private-" not in "".join(traceback.format_exception(captured.value))
    assert harness.closed == list(reversed(harness.created))


@pytest.mark.parametrize(("error", "category"), [
    (TimeoutError("private-timeout-sentinel"), "timeout"),
    (SQLAlchemyError("private-query-and-parameters-sentinel"), "database"),
    (SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE), "database"),
])
@pytest.mark.asyncio
async def test_run_recovery_diagnostics_do_not_retain_raw_storage_error(
    monkeypatch: pytest.MonkeyPatch, error: Exception, category: str,
) -> None:
    harness = LifecycleHarness(monkeypatch, "none")
    monkeypatch.setattr(harness, "interrupt_expired_runs", AsyncMock(side_effect=error))
    app = bootstrap.create_production_app(settings=production_settings())
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        async with app.router.lifespan_context(app):
            pytest.fail("failed startup must not serve")
    assert captured.value.__notes__ == [
        f"lifecycle_stage=run_recovery; failure_category={category}",
    ]
    assert captured.value.__context__ is captured.value.__cause__ is None
    assert "private-" not in "".join(traceback.format_exception(captured.value))
