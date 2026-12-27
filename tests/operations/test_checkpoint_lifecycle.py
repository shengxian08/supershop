import asyncio
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.operations.checkpoints.blocking import owned_thread
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError
from tests.test_production_bootstrap import production_settings


@pytest.mark.asyncio
async def test_cancellation_joins_file_writer_before_caller_cleans_up(tmp_path: Path) -> None:
    entered, finish = threading.Event(), threading.Event()

    def write() -> None:
        entered.set()
        assert finish.wait(5)
        (tmp_path / "owned").write_bytes(b"finished")

    task = asyncio.create_task(owned_thread(write))
    try:
        while not entered.is_set():
            await asyncio.sleep(0.001)
        task.cancel()
        await asyncio.sleep(0.01)
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
    finally:
        finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (tmp_path / "owned").read_bytes() == b"finished"


@pytest.mark.asyncio
@pytest.mark.parametrize("code", ["RECOVERY_REVIEW_REQUIRED", "RECOVERY_GUARD_UNAVAILABLE"])
@pytest.mark.parametrize("mode", ["production", "demo", "injected", "openai"])
async def test_quarantine_precedes_providers_and_disposes_engine(
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    mode: str,
    tmp_path: Path,
) -> None:
    engine = AsyncMock()
    monkeypatch.setattr(bootstrap, "build_async_engine", lambda settings: engine)
    check = AsyncMock(side_effect=CheckpointError(code))
    monkeypatch.setattr(bootstrap, "ensure_recovery_released", check)

    def forbidden(*args: object, **kwargs: object) -> None:
        pytest.fail("quarantined startup must not construct providers or install dependencies")

    for name in [
        "_build_openai_http_client",
        "_build_jwks_http_client",
        "_compose_api_dependencies",
        "install_api_dependencies",
    ]:
        monkeypatch.setattr(bootstrap, name, forbidden)
    from tests.test_bootstrap import CallerOwnedProvider, valid_openai_settings, valid_settings
    from tests.test_demo_bootstrap import demo_settings

    if mode == "production":
        app = bootstrap.create_production_app(settings=production_settings())
    elif mode == "demo":
        (tmp_path / "index.html").write_text(
            '<html><script src="/assets/app.js"></script></html>',
            encoding="utf-8",
        )
        (tmp_path / "assets").mkdir()
        (tmp_path / "assets/app.js").write_text("void 0", encoding="utf-8")
        (tmp_path / "assets/app.css").write_text("body{}", encoding="utf-8")
        app = bootstrap.create_demo_app(settings=demo_settings(tmp_path))
    elif mode == "injected":
        app = bootstrap.create_app(settings=valid_settings(), model_provider=CallerOwnedProvider())
    else:
        app = bootstrap.create_openai_app(settings=valid_openai_settings())
    expected = (
        bootstrap.BootstrapConfigurationError if mode in {"production", "demo"} else CheckpointError
    )
    with pytest.raises(expected):
        async with app.router.lifespan_context(app):
            pytest.fail("quarantined database must never serve")
    check.assert_awaited_once_with(engine)
    engine.dispose.assert_awaited_once()
