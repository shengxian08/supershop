import pytest
from fastapi import FastAPI

from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.entrypoints import portfolio_demo


@pytest.mark.parametrize(
    ("provider", "overrides", "expected"),
    [
        ("deepseek", {}, (120.0, 45.0)),
        ("deterministic", {}, (30.0, 15.0)),
        ("deepseek", {"agent_run_timeout_seconds": 20.0,
                      "agent_model_timeout_seconds": 7.0}, (20.0, 7.0)),
        ("deepseek", {"agent_run_timeout_seconds": 5.0}, (5.0, 5.0)),
    ],
)
def test_real_demo_deadlines_reach_the_whole_factory_and_respect_operator_limits(
    monkeypatch: pytest.MonkeyPatch, provider: str, overrides: dict[str, float],
    expected: tuple[float, float],
) -> None:
    original = Settings.model_construct(
        environment=AppEnvironment.DEMO, demo_provider=provider
    ).model_copy(update=overrides)
    captured: list[Settings] = []
    app = FastAPI()

    def compose(*, settings: Settings) -> FastAPI:
        captured.append(settings)
        return app

    monkeypatch.setattr(portfolio_demo, "Settings", lambda: original)
    monkeypatch.setattr(portfolio_demo, "create_portfolio_demo_app", compose)
    assert portfolio_demo.create_app() is app
    assert (captured[0].agent_run_timeout_seconds,
            captured[0].agent_model_timeout_seconds) == expected
    assert captured[0].agent_max_reserved_tokens == original.agent_max_reserved_tokens
    assert captured[0].agent_max_steps == original.agent_max_steps
    assert original.agent_run_timeout_seconds == overrides.get("agent_run_timeout_seconds", 30)
