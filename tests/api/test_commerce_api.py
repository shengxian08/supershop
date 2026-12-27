from collections.abc import AsyncIterator
from typing import cast

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from ecommerce_agent.agent.application.service import AgentChatService
from ecommerce_agent.api.app import create_http_app
from ecommerce_agent.api.dependencies import (
    ApiDependencies,
    BearerActorResolver,
    StaticActorResolver,
    install_api_dependencies,
)
from tests.api.test_app import ACTOR, AlwaysReadyProbe, RejectingTokenVerifier


def commerce_app(*, authenticated: bool = False) -> FastAPI:
    app = create_http_app(app_name="Commerce Test", production_safe=True)
    install_api_dependencies(app, ApiDependencies(
        agent_chat_service=cast(AgentChatService, object()),
        actor_resolver=(StaticActorResolver(ACTOR) if authenticated
                        else BearerActorResolver(RejectingTokenVerifier())),
        readiness_probe=AlwaysReadyProbe(),
    ))
    return app


PRODUCT = {
    "client_request_id": "7da7c07d-eea8-4566-85ae-5dfb3a47b411",
    "sku": "REAL-PRODUCT-001", "name": "自营商品", "description": "商品说明",
    "price_minor": 12345, "currency": "CNY",
}


@pytest.mark.parametrize("path", ["/storefront/products", "/commerce/access"])
@pytest.mark.asyncio
async def test_customer_pages_require_identity_and_never_cache_errors(path: str) -> None:
    async with AsyncClient(
        transport=ASGITransport(app=commerce_app()), base_url="http://test",
    ) as client:
        response = await client.get(path)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_catalog_write_requires_authentication_and_never_caches_error() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=commerce_app()), base_url="http://test"
    ) as client:
        response = await client.post("/commerce/products", json=PRODUCT)
    assert response.status_code == 401
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["error"]["code"] == "AUTHENTICATION_REQUIRED"


@pytest.mark.parametrize("field,value", [
    ("tenant_id", "00000000-0000-4000-8000-000000000001"),
    ("role", "catalog_manager"), ("is_active", True), ("price_minor", 1.25),
    ("price_minor", True), ("price_minor", 9_000_000_000_001),
    ("price_minor", "12345"),
])
@pytest.mark.asyncio
async def test_catalog_input_rejects_identity_injection_and_noninteger_money(
    field: str, value: object,
) -> None:
    async with AsyncClient(
        transport=ASGITransport(app=commerce_app(authenticated=True)), base_url="http://test"
    ) as client:
        response = await client.post("/commerce/products", json={**PRODUCT, field: value})
    assert response.status_code == 422
    assert response.headers["cache-control"] == "no-store"
    assert "REAL-PRODUCT-001" not in response.text


@pytest.mark.asyncio
async def test_catalog_payload_limit_runs_before_json_validation() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=commerce_app()), base_url="http://test"
    ) as client:
        response = await client.post(
            "/commerce/products", content=b"PRIVATE_PAYLOAD" * 3000,
            headers={"content-type": "application/json"},
        )
    assert response.status_code == 413
    assert response.headers["cache-control"] == "no-store"
    assert "PRIVATE_PAYLOAD" not in response.text


@pytest.mark.asyncio
async def test_catalog_configuration_absence_fails_closed() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=commerce_app(authenticated=True)), base_url="http://test"
    ) as client:
        response = await client.post("/commerce/products", json=PRODUCT)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CATALOG_STORAGE_UNAVAILABLE"


@pytest.mark.asyncio
async def test_chunked_catalog_body_is_bounded_before_parsing() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"x" * 20000
        yield b"x" * 20000
        raise AssertionError("Must stop receiving at the size limit")

    async with AsyncClient(
        transport=ASGITransport(app=commerce_app()), base_url="http://test",
    ) as client:
        response = await client.post("/commerce/products", content=chunks())
    assert response.status_code == 413
    assert response.headers["x-trace-id"]
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_catalog_receive_failure_is_inside_safe_error_boundary(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing_stream() -> AsyncIterator[bytes]:
        yield b"{"
        raise RuntimeError("PRIVATE_RECEIVE_FAILURE")

    async with AsyncClient(
        transport=ASGITransport(app=commerce_app(), raise_app_exceptions=True),
        base_url="http://test",
    ) as client:
        response = await client.post("/commerce/products", content=failing_stream())
    assert response.status_code == 500
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-trace-id"]
    assert "PRIVATE_RECEIVE_FAILURE" not in response.text + caplog.text
