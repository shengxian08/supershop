"""File-configured complete commerce distribution; imports do not read secrets or connect."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent import bootstrap
from ecommerce_agent.operations.deployment.configuration import load_settings
from ecommerce_agent.operations.deployment.privileges import verify_runtime


def create_app() -> FastAPI:
    app = None
    with suppress(Exception):
        settings = load_settings()
        app = bootstrap.create_production_app(settings=settings)
    if app is None:
        raise bootstrap.BootstrapConfigurationError("Commerce deployment configuration is invalid.")
    assert settings.database_url is not None
    database_url = settings.database_url.get_secret_value()
    original = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        engine = create_async_engine(database_url)
        try:
            await verify_runtime(engine)
        finally:
            await engine.dispose()
        async with original(application):
            yield

    app.router.lifespan_context = lifespan
    return app
