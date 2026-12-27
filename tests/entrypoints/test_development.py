import importlib
import inspect
import sys
from collections.abc import Iterator
from types import ModuleType

import fastapi
import httpx
import pytest
from fastapi import FastAPI

import ecommerce_agent.agent.runtime.runtime as runtime_module
import ecommerce_agent.api.app as api_app_module
import ecommerce_agent.bootstrap as bootstrap
import ecommerce_agent.core.settings as settings_module
import ecommerce_agent.infrastructure.models.openai_responses as provider_module
from ecommerce_agent.core.settings import AppEnvironment, Settings

MODULE_NAME = "ecommerce_agent.entrypoints.development"


@pytest.fixture(autouse=True)
def unload_development_entrypoint() -> Iterator[None]:
    sys.modules.pop(MODULE_NAME, None)
    yield
    sys.modules.pop(MODULE_NAME, None)


def import_development() -> ModuleType:
    return importlib.import_module(MODULE_NAME)


def test_import_constructs_no_settings_app_engine_client_provider_or_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    construction_calls: list[str] = []

    def unexpected(name: str) -> object:
        construction_calls.append(name)
        raise AssertionError(f"{name} constructed during module import")

    class ExplodingSettings:
        def __init__(self) -> None:
            unexpected("Settings")

    class ExplodingFastAPI:
        def __init__(self) -> None:
            unexpected("FastAPI")

    class ExplodingAsyncClient:
        def __init__(self) -> None:
            unexpected("AsyncClient")

    monkeypatch.setattr(settings_module, "Settings", ExplodingSettings)
    monkeypatch.setattr(fastapi, "FastAPI", ExplodingFastAPI)
    monkeypatch.setattr(httpx, "AsyncClient", ExplodingAsyncClient)
    monkeypatch.setattr(
        bootstrap,
        "create_openai_app",
        lambda **kwargs: unexpected("create_openai_app"),
        raising=False,
    )
    monkeypatch.setattr(
        bootstrap,
        "build_async_engine",
        lambda *args, **kwargs: unexpected("Engine"),
    )
    monkeypatch.setattr(
        provider_module,
        "OpenAIResponsesModelProvider",
        lambda *args, **kwargs: unexpected("Provider"),
    )
    monkeypatch.setattr(
        runtime_module,
        "AgentRuntime",
        lambda *args, **kwargs: unexpected("Runtime"),
    )
    monkeypatch.setattr(
        api_app_module,
        "create_http_app",
        lambda *args, **kwargs: unexpected("FastAPI factory"),
    )

    module = import_development()

    assert construction_calls == []
    assert not hasattr(module, "app")
    assert tuple(inspect.signature(module.create_app).parameters) == ()


def test_zero_argument_factory_constructs_settings_once_and_delegates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = import_development()
    settings = Settings(environment=AppEnvironment.TESTING)
    settings_calls = 0
    delegated: list[Settings] = []
    expected_app = FastAPI()

    def build_settings() -> Settings:
        nonlocal settings_calls
        settings_calls += 1
        return settings

    def create_configured_app(*, settings: Settings) -> FastAPI:
        delegated.append(settings)
        return expected_app

    monkeypatch.setattr(module, "Settings", build_settings)
    monkeypatch.setattr(module.bootstrap, "create_openai_app", create_configured_app)

    app = module.create_app()

    assert app is expected_app
    assert settings_calls == 1
    assert delegated == [settings]


def test_zero_argument_factory_rejects_production_before_delegation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    module = import_development()
    settings_calls = 0
    delegation_calls: list[Settings] = []

    def build_settings() -> Settings:
        nonlocal settings_calls
        settings_calls += 1
        return Settings(environment=AppEnvironment.PRODUCTION)

    def unexpected_delegation(*, settings: Settings) -> FastAPI:
        delegation_calls.append(settings)
        raise AssertionError("production entrypoint delegated")

    monkeypatch.setattr(module, "Settings", build_settings)
    monkeypatch.setattr(module.bootstrap, "create_openai_app", unexpected_delegation)

    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        module.create_app()

    assert str(captured.value) == "Development entrypoint is not available in production."
    assert settings_calls == 1
    assert delegation_calls == []
