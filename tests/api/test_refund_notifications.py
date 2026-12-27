import asyncio
import time
from collections.abc import AsyncIterator
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from ecommerce_agent.api.dependencies import get_refund_notification_service
from ecommerce_agent.api.routes import refund_notifications
from ecommerce_agent.commerce.aftersales import RefundError
from ecommerce_agent.commerce.purchasing import PurchaseError
from ecommerce_agent.commerce.refund_notification_service import (
    RefundNotificationProvider,
    RefundNotificationService,
)
from ecommerce_agent.commerce.refund_notifications import (
    RefundNotification,
    RefundNotificationRepository,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "disabled",
        "invalid",
        "storage",
        "oversize",
        "read_timeout",
        "verify_timeout",
        "storage_timeout",
    ],
)
async def test_callback_bounded_durable_ack_and_fixed_safe_errors(
    scenario: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = Mock(spec=RefundNotificationProvider)
    provider.key = "provider"
    provider.notification.return_value = RefundNotification(
        "event",
        "a" * 64,
        uuid4().hex,
        uuid4().hex,
        "transaction",
        "refund",
        100,
        100,
        "succeeded",
    )
    repository = AsyncMock(spec=RefundNotificationRepository)
    service = RefundNotificationService(
        cast(RefundNotificationRepository, repository),
        cast(RefundNotificationProvider, provider),
    )
    app = FastAPI()
    app.include_router(refund_notifications.router)
    app.dependency_overrides[get_refund_notification_service] = lambda: (
        None if scenario == "disabled" else service
    )
    if scenario == "invalid":
        provider.notification.side_effect = RefundError("REFUND_VERIFICATION_FAILED")
    if scenario == "storage":
        repository.notify.side_effect = PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
    if scenario.endswith("timeout"):
        monkeypatch.setattr(refund_notifications, "_DEADLINE_SECONDS", 0.02)
    if scenario == "verify_timeout":

        def delayed_verify(*_: object) -> RefundNotification:
            time.sleep(0.2)
            return cast(RefundNotification, provider.notification.return_value)

        provider.notification.side_effect = delayed_verify
    if scenario == "storage_timeout":

        async def delayed_notify(*_: object) -> None:
            await asyncio.sleep(1)

        repository.notify.side_effect = delayed_notify

    async def body() -> AsyncIterator[bytes]:
        yield b"safe callback bytes"
        if scenario == "oversize":
            yield b"x" * 256 * 1024
        if scenario == "read_timeout":
            await asyncio.sleep(1)
        yield b""

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/payments/wechatpay/refund-notify",
            content=body(),
            headers={"Authorization": "Bearer invalid-and-unused", "Cookie": "invalid-and-unused"},
        )
    expected = {
        "success": 204,
        "disabled": 503,
        "invalid": 400,
        "storage": 503,
        "oversize": 413,
        "read_timeout": 408,
        "verify_timeout": 408,
        "storage_timeout": 408,
    }[scenario]
    assert response.status_code == expected
    assert response.headers["cache-control"] == "no-store"
    if expected == 204:
        assert response.content == b""
        repository.notify.assert_awaited_once_with("provider", provider.notification.return_value)
    else:
        assert response.json() == {
            "code": "FAIL",
            "message": {
                503: "Service unavailable.",
                400: "Invalid notification.",
                413: "Request too large.",
                408: "Incomplete request.",
            }[expected],
        }
    provider.query.assert_not_called()
    provider.submit.assert_not_called()
    if scenario in ("disabled", "invalid", "oversize", "read_timeout", "verify_timeout"):
        repository.notify.assert_not_awaited()
