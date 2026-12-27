"""Portfolio Demo ASGI factory; resources are created only inside lifespan."""

from contextlib import suppress

from fastapi import FastAPI

from ecommerce_agent import bootstrap
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.portfolio.app import create_portfolio_demo_app


def create_app() -> FastAPI:
    settings = None
    with suppress(Exception):
        settings = Settings()
    if settings is None:
        raise bootstrap.BootstrapConfigurationError(
            "Portfolio Demo configuration is invalid."
        )
    if settings.environment is AppEnvironment.DEMO and settings.demo_provider == "deepseek":
        updates: dict[str, float] = {}
        if "agent_run_timeout_seconds" not in settings.model_fields_set:
            updates["agent_run_timeout_seconds"] = 120.0
        if "agent_model_timeout_seconds" not in settings.model_fields_set:
            updates["agent_model_timeout_seconds"] = min(
                45.0, updates.get("agent_run_timeout_seconds", settings.agent_run_timeout_seconds)
            )
        settings = settings.model_copy(update=updates)
    return create_portfolio_demo_app(settings=settings)
