import importlib
import sys
import traceback
from collections.abc import Iterator
from types import ModuleType

import pytest
from fastapi import FastAPI

import ecommerce_agent.bootstrap as bootstrap
import ecommerce_agent.core.settings as settings_module
from ecommerce_agent.core.settings import AppEnvironment, Settings

MODULE_NAME = "ecommerce_agent.entrypoints.production"


@pytest.fixture(autouse=True)
def unload_production_entrypoint() -> Iterator[None]:
    sys.modules.pop(MODULE_NAME, None)
    yield
    sys.modules.pop(MODULE_NAME, None)


def import_production() -> ModuleType:
    return importlib.import_module(MODULE_NAME)


def test_import_does_not_construct_settings_or_application(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    constructed: list[str] = []

    class ExplodingSettings:
        def __init__(self) -> None:
            constructed.append("settings")
            raise AssertionError("settings constructed during import")

    monkeypatch.setattr(settings_module, "Settings", ExplodingSettings)
    monkeypatch.setattr(
        bootstrap,
        "create_production_app",
        lambda **kwargs: (_ for _ in ()).throw(AssertionError("app during import")),
        raising=False,
    )

    module = import_production()

    assert constructed == []
    assert not hasattr(module, "app")


def test_production_entrypoint_loads_settings_and_delegates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(environment=AppEnvironment.PRODUCTION)
    expected = FastAPI()
    monkeypatch.setattr(settings_module, "Settings", lambda: settings)
    monkeypatch.setattr(bootstrap, "create_production_app", lambda *, settings: expected)

    assert import_production().create_app() is expected


def test_production_entrypoint_sanitizes_settings_source_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail() -> None:
        raise ValueError("private-environment-sentinel")

    monkeypatch.setattr(settings_module, "Settings", fail)
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        import_production().create_app()
    assert captured.value.__context__ is None and captured.value.__cause__ is None
    assert "private-environment-sentinel" not in "".join(traceback.format_exception(captured.value))
