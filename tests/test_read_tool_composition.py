from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from ecommerce_agent.agent.models.contracts import ModelAnswer
from ecommerce_agent.agent.models.scripted import ScriptedModelProvider
from ecommerce_agent.bootstrap import create_app
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.tools.contracts import to_mutable_json_object
from tests.integration.ordering_data import CUSTOMER_A, TENANT_A


@pytest.mark.asyncio
async def test_chat_exposes_exactly_the_four_approved_read_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An admitted database needs no tool SQL for this answer; verify real tool composition."""
    monkeypatch.setattr("ecommerce_agent.bootstrap.configure_logging", lambda level: None)
    monkeypatch.setattr("ecommerce_agent.bootstrap.ensure_recovery_released", AsyncMock())
    provider = ScriptedModelProvider((ModelAnswer(content="How can I help?"),))
    app = create_app(
        settings=Settings(
            environment=AppEnvironment.TESTING,
            database_url=SecretStr("postgresql+asyncpg://unused:unused@127.0.0.1/unused"),
            development_tenant_id=TENANT_A,
            development_customer_id=CUSTOMER_A,
        ),
        model_provider=provider,
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.post("/agent/chat", json={"message": "Hello"})

    assert response.status_code == 200
    assert {tool.name for tool in provider.requests[0].tools} == {
        "get_order", "get_order_status", "search_products", "get_product_detail",
    }
    for tool in provider.requests[0].tools:
        schema = to_mutable_json_object(tool.input_schema)
        assert schema["additionalProperties"] is False
        properties = schema["properties"]
        required = schema["required"]
        assert isinstance(properties, dict)
        assert isinstance(required, list)
        assert len(required) == len(properties)
        assert all(name in required for name in properties)
        assert not {"tenant_id", "customer_id", "role"}.intersection(properties)
