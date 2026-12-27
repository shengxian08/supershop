"""Production ASGI factory; resources are created only by its application lifespan."""

from contextlib import suppress

from fastapi import FastAPI

from ecommerce_agent import bootstrap
from ecommerce_agent.core.settings import Settings


def create_app() -> FastAPI:
    settings = None
    with suppress(Exception):
        settings = Settings()
    if settings is None:
        raise bootstrap.BootstrapConfigurationError("Production configuration is invalid.")
    return bootstrap.create_production_app(settings=settings)
