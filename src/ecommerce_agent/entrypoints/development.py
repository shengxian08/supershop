from fastapi import FastAPI

from ecommerce_agent import bootstrap
from ecommerce_agent.bootstrap import BootstrapConfigurationError
from ecommerce_agent.core.settings import AppEnvironment, Settings


def create_app() -> FastAPI:
    settings = Settings()
    if settings.environment is AppEnvironment.PRODUCTION:
        raise BootstrapConfigurationError(
            "Development entrypoint is not available in production."
        )
    return bootstrap.create_openai_app(settings=settings)
