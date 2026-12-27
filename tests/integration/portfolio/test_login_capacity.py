from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.api.identity import identity_exception_handler
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.infrastructure.database.browser_identity import PostgresBrowserIdentityStore
from ecommerce_agent.infrastructure.database.models import BrowserSessionRow
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER, PORTFOLIO_MERCHANT
from ecommerce_agent.portfolio.identity import PortfolioIdentityService
from ecommerce_agent.portfolio.seed import ensure_base_anchors
from ecommerce_agent.portfolio.web import install_portfolio_web
from tests.integration.identity.test_browser_session_capacity import capacity_factory

__all__ = ["capacity_factory"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
ORIGIN = "http://127.0.0.1:18202"


async def demo_identity(
    factory: async_sessionmaker[AsyncSession],
) -> PortfolioIdentityService:
    await ensure_base_anchors(factory)
    async with factory.begin() as session:
        await session.execute(delete(BrowserSessionRow).where(
            BrowserSessionRow.tenant_id == PORTFOLIO_CUSTOMER.tenant_id,
            BrowserSessionRow.issuer == PortfolioIdentityService.issuer,
        ))
    return PortfolioIdentityService(
        origin=ORIGIN, key=b"k" * 32,
        store=PostgresBrowserIdentityStore(factory, identity_capacity_policy="evict_oldest"),
    )


async def test_http_twenty_relogins_and_role_switch_replace_the_persisted_cookie(
    capacity_factory: async_sessionmaker[AsyncSession], tmp_path: Path,
) -> None:
    service = await demo_identity(capacity_factory)
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>workspace</title>")
    app = FastAPI()
    app.add_exception_handler(IdentityError, identity_exception_handler)
    install_portfolio_web(app, directory=tmp_path, identity=service)
    previous: str | None = None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        for _ in range(20):
            response = await client.post(
                "/demo/login/customer", headers={"Origin": ORIGIN},
                data={"username": "linxiao", "password": "demo2026"},
            )
            assert response.status_code == 303
            current = client.cookies.get(service.session_cookie_name)
            assert current is not None
            assert (await service.get_session(current)).session.actor == PORTFOLIO_CUSTOMER
            if previous is not None:
                with pytest.raises(IdentityError) as captured:
                    await service.get_session(previous)
                assert captured.value.code == "SESSION_EXPIRED"
            previous = current
        merchant = await client.post(
            "/demo/login/merchant", headers={"Origin": ORIGIN},
            data={"username": "zhouning", "password": "demo2026"},
        )
        assert merchant.status_code == 303
        handle = client.cookies.get(service.session_cookie_name)
        assert handle is not None
        assert (await service.get_session(handle)).session.actor == PORTFOLIO_MERCHANT
        assert previous is not None
        with pytest.raises(IdentityError):
            await service.get_session(previous)
    async with capacity_factory() as session:
        rows = (await session.execute(
            BrowserSessionRow.__table__.select().where(
                BrowserSessionRow.tenant_id == PORTFOLIO_CUSTOMER.tenant_id,
                BrowserSessionRow.issuer == PortfolioIdentityService.issuer,
                BrowserSessionRow.revoked_at.is_(None),
            ),
        )).all()
    assert len(rows) == 1
    assert rows[0].actor_subject == PORTFOLIO_MERCHANT.subject


async def test_revoked_previous_cookie_is_ignored_but_storage_errors_are_not(
    capacity_factory: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = await demo_identity(capacity_factory)
    old = await service.issue_session("customer")
    context = await service.get_session(old)
    await service.logout(old, context.csrf_token)
    new = await service.issue_session("customer", previous_handle=old)
    assert (await service.get_session(new)).session.actor == PORTFOLIO_CUSTOMER
    monkeypatch.setattr(service._portfolio_store, "get_session", AsyncMock(
        side_effect=IdentityError("STORAGE_UNAVAILABLE"),
    ))
    with pytest.raises(IdentityError) as captured:
        await service.issue_session("customer", previous_handle=new)
    assert captured.value.code == "STORAGE_UNAVAILABLE"
    assert not service._sessions
