from uuid import uuid4

import httpx
import pytest

from tests.api.test_commerce_api import commerce_app


@pytest.mark.asyncio
async def test_payment_config_is_authenticated_and_disabled_without_provider() -> None:
    for authenticated in (False, True):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(commerce_app(authenticated=authenticated)),
            base_url="http://test",
        ) as client:
            response = await client.get("/commerce/payments/config")
            assert response.status_code == (200 if authenticated else 401)
            assert response.headers["cache-control"] == "no-store"
            if authenticated:
                assert response.json() == {
                    "enabled": False,
                    "provider": "wechatpay",
                    "mode": "native",
                }
                unavailable = await client.post(
                    f"/commerce/orders/{uuid4()}/payment",
                    json={
                        "client_request_id": str(uuid4()),
                    },
                )
                assert unavailable.status_code == 503
            webhook = await client.post("/payments/wechatpay/notify", content=b"untrusted")
            assert webhook.status_code == 503
