import importlib
import importlib.util
import sys
import traceback
from collections.abc import Iterator

import pytest
from fastapi import FastAPI

import ecommerce_agent.bootstrap as bootstrap
import ecommerce_agent.core.settings as settings_module

MODULE = "ecommerce_agent.entrypoints.demo"


@pytest.fixture(autouse=True)
def unload_demo() -> Iterator[None]:
    sys.modules.pop(MODULE, None)
    yield
    sys.modules.pop(MODULE, None)


def test_demo_entrypoint_import_has_no_io(monkeypatch: pytest.MonkeyPatch) -> None:
    assert importlib.util.find_spec(MODULE) is not None, "Demo entrypoint must exist"

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("import must not construct Settings/App/resources")

    monkeypatch.setattr(settings_module, "Settings", forbidden)
    monkeypatch.setattr(bootstrap, "create_demo_app", forbidden, raising=False)
    module = importlib.import_module(MODULE)
    assert not hasattr(module, "app")


def test_demo_entrypoint_loads_settings_only_when_called(monkeypatch: pytest.MonkeyPatch) -> None:
    assert importlib.util.find_spec(MODULE) is not None, "Demo entrypoint must exist"
    settings = settings_module.Settings()
    expected = FastAPI()
    monkeypatch.setattr(settings_module, "Settings", lambda: settings)
    monkeypatch.setattr(bootstrap, "create_demo_app", lambda *, settings: expected, raising=False)
    assert importlib.import_module(MODULE).create_app() is expected


def test_demo_entrypoint_sanitizes_raw_environment_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    assert importlib.util.find_spec(MODULE) is not None, "Demo entrypoint must exist"
    monkeypatch.setenv("ECOMMERCE_AGENT_DEMO_PROVIDER", "private-config-sentinel")
    with pytest.raises(bootstrap.BootstrapConfigurationError) as captured:
        importlib.import_module(MODULE).create_app()
    assert str(captured.value) == "Demo configuration is invalid."
    assert captured.value.__context__ is None and captured.value.__cause__ is None
    assert "private-" not in "".join(traceback.format_exception(captured.value))
