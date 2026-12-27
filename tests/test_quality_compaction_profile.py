from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ecommerce_agent.bootstrap import BootstrapConfigurationError
from ecommerce_agent.portfolio.app import create_portfolio_demo_app
from tests.test_portfolio_quality_profile import settings


def test_compaction_is_explicit_and_only_available_for_dashscope_quality_demo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = settings(tmp_path, monkeypatch)
    monkeypatch.setenv("PORTFOLIO_QUALITY_PROFILE", "true")
    base_url = "http://127.0.0.1:8127"
    preview = TestClient(create_portfolio_demo_app(settings=config), base_url=base_url)
    assert preview.get("/demo/meta").json()["quality_compact_shopping_payload"] is False

    monkeypatch.setenv("PORTFOLIO_QUALITY_COMPACT_SHOPPING_PAYLOAD", "true")
    with pytest.raises(BootstrapConfigurationError):
        create_portfolio_demo_app(settings=config)

    monkeypatch.setenv("PORTFOLIO_QUALITY_OPENAI_API_KEY", "synthetic-key")
    config = config.model_copy(update={"demo_provider": "openai"})
    preview = TestClient(create_portfolio_demo_app(settings=config), base_url=base_url)
    assert preview.get("/demo/meta").json()["quality_compact_shopping_payload"] is True
