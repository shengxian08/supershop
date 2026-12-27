import asyncio
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.infrastructure.payments import WechatPayOptions
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from tests.infrastructure.payments.test_wechatpay import keys, options
from tests.integration.api.test_production_sessions import (
    ProductionHarness,
    app_lifespan,
    install_remote_stubs,
)
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory
from tests.test_production_bootstrap import production_settings

__all__ = ["factory", "keys", "options"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_all_configured_workers_are_observed_and_shutdown_balances_slots(
    factory: async_sessionmaker[AsyncSession],
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    options: WechatPayOptions,
    tmp_path: Path,
) -> None:
    del factory  # The fixture gives every worker an empty, migrated commerce database.
    install_remote_stubs(monkeypatch, ProductionHarness(migrated_postgres_url))
    remote_calls: list[str] = []

    def forbidden(request: httpx.Request) -> httpx.Response:
        remote_calls.append(request.url.path)
        raise AssertionError("Idle workers must not call a provider")

    for builder in ("_build_payment_http_client", "_build_image_http_client"):
        monkeypatch.setattr(
            bootstrap, builder, lambda: httpx.AsyncClient(transport=httpx.MockTransport(forbidden))
        )
    before_close: list[str] = []
    close = OtelTelemetry.aclose

    async def capture_close(telemetry: OtelTelemetry) -> None:
        before_close.append(telemetry.render_metrics().decode())
        await close(telemetry)

    monkeypatch.setattr(OtelTelemetry, "aclose", capture_close)
    settings = production_settings(
        database_url=SecretStr(migrated_postgres_url),
        auth_issuer="https://phase2a-issuer.example.test",
        auth_audience="phase2a-ecommerce",
        auth_jwks_url="https://phase2a-issuer.example.test/jwks",
        wechatpay_mchid=options.mchid,
        wechatpay_appid=options.appid,
        wechatpay_merchant_serial=options.merchant_serial,
        wechatpay_private_key_pem=options.private_key_pem,
        wechatpay_api_v3_key=options.api_v3_key,
        wechatpay_public_key_id=options.platform_public_key_id,
        wechatpay_public_key_pem=SecretStr(options.public_key_pem),
        wechatpay_notify_url=options.notify_url,
        wechatpay_bill_tenant_id=MANAGER.tenant_id,
        image_storage_dir=str(tmp_path),
        openai_images_model="synthetic-image",
    )
    app = bootstrap.create_production_app(settings=settings)
    slots = [
        (kind, 0)
        for kind in (
            "payment",
            "refund",
            "refund_notification",
            "payment_review",
            "refund_review",
            "trade_bill",
            "reservation_expiry",
            "image",
        )
    ]
    slots.append(("image", 1))
    async with (
        app_lifespan(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="https://test") as client,
    ):
        async with asyncio.timeout(5):
            while True:
                response = await client.get("/metrics")
                output = response.text
                if all(
                    f'commerce_workers_active{{slot="{slot}",worker_kind="{kind}"}} 1.0' in output
                    for kind, slot in slots
                ):
                    break
                await asyncio.sleep(0.02)
        assert response.headers["cache-control"] == "no-store"
        assert "PRIVATE" not in output and str(MANAGER.tenant_id) not in output
        task = next(t for t in asyncio.all_tasks() if t.get_name() == "commerce-image-worker-0")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        output = (await client.get("/metrics")).text
        assert 'commerce_workers_active{slot="0",worker_kind="image"} 0.0' in output
        assert 'commerce_workers_expected{slot="0",worker_kind="image"} 1.0' in output
        assert 'commerce_workers_active{slot="1",worker_kind="image"} 1.0' in output
    assert len(before_close) == 1 and remote_calls == []
    for kind, slot in slots:
        for metric in ("commerce_workers_expected", "commerce_workers_active"):
            assert f'{metric}{{slot="{slot}",worker_kind="{kind}"}} 0.0' in before_close[0]
