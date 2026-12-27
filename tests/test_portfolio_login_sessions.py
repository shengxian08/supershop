# ruff: noqa: RUF001
import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from ecommerce_agent.api.identity import identity_exception_handler
from ecommerce_agent.identity.contracts import IdentityError, IdentityErrorCode
from ecommerce_agent.identity.ports import BrowserIdentityStore
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER, PORTFOLIO_MERCHANT
from ecommerce_agent.portfolio.identity import PortfolioIdentityService
from ecommerce_agent.portfolio.web import install_portfolio_web


def login_app(tmp_path: Path, service: PortfolioIdentityService) -> FastAPI:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>workspace</title>")
    app = FastAPI()
    app.add_exception_handler(IdentityError, identity_exception_handler)
    install_portfolio_web(app, directory=tmp_path, identity=service)
    return app


@pytest.mark.asyncio
async def test_memory_login_replaces_only_the_current_browser_and_switches_persona() -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    other_browser = await service.issue_session("customer")
    previous = await service.issue_session("customer")
    for _ in range(20):
        current = await service.issue_session("customer", previous_handle=previous)
        with pytest.raises(IdentityError) as captured:
            await service.get_session(previous)
        assert captured.value.code == "SESSION_EXPIRED"
        previous = current
    merchant = await service.issue_session("merchant", previous_handle=previous)
    assert (await service.get_session(merchant)).session.actor == PORTFOLIO_MERCHANT
    assert (await service.get_session(other_browser)).session.actor == PORTFOLIO_CUSTOMER
    with pytest.raises(IdentityError):
        await service.get_session(previous)
    assert len(service._sessions) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("previous", ["not-a-session", "失效会话", "x" * 257])
async def test_bad_previous_cookie_does_not_block_valid_credentials(previous: str) -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    handle = await service.issue_session("customer", previous_handle=previous)
    assert (await service.get_session(handle)).session.actor == PORTFOLIO_CUSTOMER


@pytest.mark.asyncio
async def test_expired_or_wrong_signature_cookie_does_not_revoke_another_browser() -> None:
    clock = [datetime(2026, 10, 13, 6, tzinfo=UTC)]
    service = PortfolioIdentityService(
        origin="http://127.0.0.1:8002", key=b"k" * 32, now=lambda: clock[0],
    )
    expired = await service.issue_session("customer")
    clock[0] += timedelta(hours=9)
    other = await service.issue_session("merchant")
    handle = await service.issue_session("customer", previous_handle=expired)
    forged = handle[:-1] + ("a" if handle[-1] != "a" else "b")
    fresh = await service.issue_session("customer", previous_handle=forged)
    assert (await service.get_session(other)).session.actor == PORTFOLIO_MERCHANT
    assert (await service.get_session(handle)).session.actor == PORTFOLIO_CUSTOMER
    assert (await service.get_session(fresh)).session.actor == PORTFOLIO_CUSTOMER


@pytest.mark.asyncio
async def test_failed_persistence_drops_the_temporary_memory_handle() -> None:
    store = AsyncMock(spec=BrowserIdentityStore)
    store.create_session.side_effect = IdentityError("STORAGE_UNAVAILABLE")
    service = PortfolioIdentityService(
        origin="http://127.0.0.1:8002", key=b"k" * 32, store=store,
    )
    with pytest.raises(IdentityError) as captured:
        await service.issue_session("customer")
    assert captured.value.code == "STORAGE_UNAVAILABLE"
    assert not service._sessions


@pytest.mark.asyncio
async def test_non_ascii_signature_is_ignored_without_losing_the_valid_session() -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    original = await service.issue_session("customer")
    forged = original.rsplit(".", 1)[0] + ".无效签名"
    with pytest.raises(IdentityError) as captured:
        await service.get_session(forged)
    assert captured.value.code == "SESSION_EXPIRED"
    current = await service.issue_session("customer", previous_handle=forged)
    assert await service.get_session(original)
    assert await service.get_session(current)


@pytest.mark.parametrize(
    ("code", "status", "message"),
    [
        ("CAPACITY_EXCEEDED", 429, "登录会话已达上限，请退出其他会话后重试。"),
        ("STORAGE_UNAVAILABLE", 503, "登录服务暂时不可用，请稍后重试。"),
        ("PROVIDER_UNAVAILABLE", 503, "登录服务暂时不可用，请稍后重试。"),
    ],
)
def test_login_failure_renders_html_without_setting_a_session_cookie(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    code: IdentityErrorCode, status: int, message: str,
) -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    monkeypatch.setattr(service, "issue_session", AsyncMock(side_effect=IdentityError(code)))
    with TestClient(login_app(tmp_path, service), base_url=service.origin) as client:
        response = client.post(
            "/demo/login/customer", headers={"Origin": service.origin},
            data={"username": "linxiao", "password": "demo2026"}, follow_redirects=False,
        )
    assert response.status_code == status
    assert response.headers["content-type"].startswith("text/html")
    assert message in response.text
    assert 'role="alert"' in response.text
    assert "no-store" in response.headers["cache-control"]
    assert "set-cookie" not in response.headers


def test_http_relogin_replaces_cookie_and_bad_credentials_preserve_current_session(
    tmp_path: Path,
) -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    with TestClient(login_app(tmp_path, service), base_url=service.origin) as client:
        handles: list[str] = []
        for _ in range(20):
            response = client.post(
                "/demo/login/customer", headers={"Origin": service.origin},
                data={"username": "linxiao", "password": "demo2026"}, follow_redirects=False,
            )
            assert response.status_code == 303
            assert response.headers["location"] == "/demo/app"
            handle = client.cookies.get(service.session_cookie_name)
            assert handle is not None
            handles.append(handle)
        invalid = client.post(
            "/demo/login/customer", headers={"Origin": service.origin},
            data={"username": "linxiao", "password": "wrong"}, follow_redirects=False,
        )
    assert invalid.status_code == 401
    assert "set-cookie" not in invalid.headers
    assert len(service._sessions) == 1
    assert asyncio.run(service.get_session(handles[-1])).session.actor == PORTFOLIO_CUSTOMER
    with pytest.raises(IdentityError):
        asyncio.run(service.get_session(handles[0]))


@pytest.mark.parametrize(
    ("username", "password"), [("中文账号", "demo2026"), ("linxiao", "中文密码")],
)
def test_non_ascii_credentials_render_invalid_login_instead_of_server_error(
    tmp_path: Path, username: str, password: str,
) -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    with TestClient(
        login_app(tmp_path, service), base_url=service.origin, raise_server_exceptions=False,
    ) as client:
        response = client.post(
            "/demo/login/customer", headers={"Origin": service.origin},
            data={"username": username, "password": password}, follow_redirects=False,
        )
    assert response.status_code == 401
    assert "账号或密码不正确" in response.text
    assert "set-cookie" not in response.headers


@pytest.mark.asyncio
async def test_chunked_login_body_cannot_bypass_the_actual_512_byte_limit(tmp_path: Path) -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)

    async def body() -> AsyncIterator[bytes]:
        yield b"username=linxiao&password=demo2026"
        yield b"&extra=" + b"x" * 600

    async with AsyncClient(
        transport=ASGITransport(login_app(tmp_path, service)), base_url=service.origin,
    ) as client:
        response = await client.post(
            "/demo/login/customer", content=body(),
            headers={"Origin": service.origin, "Content-Type": "application/x-www-form-urlencoded"},
        )
    assert response.status_code == 401
    assert "set-cookie" not in response.headers
    assert not service._sessions


@pytest.mark.parametrize("length", ["invalid", "-1"])
def test_invalid_login_content_length_is_rejected_as_invalid_credentials(
    tmp_path: Path, length: str,
) -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    with TestClient(
        login_app(tmp_path, service), base_url=service.origin, raise_server_exceptions=False,
    ) as client:
        response = client.post(
            "/demo/login/customer", data={"username": "linxiao", "password": "demo2026"},
            headers={"Origin": service.origin, "Content-Length": length}, follow_redirects=False,
        )
    assert response.status_code == 401
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize("cookie_kind", ["missing-value", "duplicate", "oversized"])
def test_malformed_cookie_header_recovers_login_without_revoking_another_session(
    tmp_path: Path, cookie_kind: str,
) -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    other = service.issue("merchant")
    malformed = {
        "missing-value": service.session_cookie_name,
        "duplicate": f"{service.session_cookie_name}={other}; "
                     f"{service.session_cookie_name}=not-a-session",
        "oversized": "unrelated=" + "x" * 8192,
    }[cookie_kind]
    with TestClient(
        login_app(tmp_path, service), base_url=service.origin, raise_server_exceptions=False,
    ) as client:
        response = client.post(
            "/demo/login/customer", headers={"Origin": service.origin, "Cookie": malformed},
            data={"username": "linxiao", "password": "demo2026"}, follow_redirects=False,
        )
        current = client.cookies.get(service.session_cookie_name)
    assert response.status_code == 303
    assert current is not None
    assert asyncio.run(service.get_session(current)).session.actor == PORTFOLIO_CUSTOMER
    assert asyncio.run(service.get_session(other)).session.actor == PORTFOLIO_MERCHANT
