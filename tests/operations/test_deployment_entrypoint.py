from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI

from ecommerce_agent import bootstrap
from ecommerce_agent.entrypoints import commerce
from ecommerce_agent.operations.deployment.configuration import DeploymentError
from tests.operations.test_deployment_configuration import config, secrets


@pytest.mark.asyncio
async def test_runtime_role_is_checked_before_original_lifespan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ecommerce_agent.operations.deployment.configuration import load_settings

    secrets(tmp_path, config())
    settings = load_settings(tmp_path)
    app = FastAPI()
    entered = []

    @asynccontextmanager
    async def original(application: FastAPI) -> AsyncIterator[None]:
        entered.append(True)
        yield

    app.router.lifespan_context = original
    engine = AsyncMock()
    verify = AsyncMock(side_effect=DeploymentError())
    monkeypatch.setattr(commerce, "load_settings", lambda: settings)
    monkeypatch.setattr(bootstrap, "create_production_app", lambda **kwargs: app)
    monkeypatch.setattr(commerce, "create_async_engine", lambda *args: engine)
    monkeypatch.setattr(commerce, "verify_runtime", verify)
    created = commerce.create_app()
    verify.assert_not_called()
    with pytest.raises(DeploymentError):
        async with created.router.lifespan_context(created):
            pytest.fail("unsafe runtime must not start")
    assert entered == []
    engine.dispose.assert_awaited_once()
    verify.side_effect = None
    async with created.router.lifespan_context(created):
        assert entered == [True]


def test_bad_configuration_has_finite_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise ValueError("PRIVATE_CONFIGURATION_VALUE")

    monkeypatch.setattr(commerce, "load_settings", fail)
    with pytest.raises(bootstrap.BootstrapConfigurationError) as failure:
        commerce.create_app()
    assert "PRIVATE" not in str(failure.value)
