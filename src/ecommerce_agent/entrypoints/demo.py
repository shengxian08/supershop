"""Isolated Demo ASGI factory; importing this module does not create resources."""

from contextlib import suppress

from fastapi import FastAPI

from ecommerce_agent import bootstrap
from ecommerce_agent.core.settings import Settings


def create_app() -> FastAPI:
    settings = None
    with suppress(Exception):
        settings = Settings()
    if settings is None:
        raise bootstrap.BootstrapConfigurationError("Demo configuration is invalid.")
    return bootstrap.create_demo_app(settings=settings)
