from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.requests import Request

from ecommerce_agent import bootstrap
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.portfolio.app import create_portfolio_demo_app
from ecommerce_agent.portfolio.fixtures import PORTFOLIO_CUSTOMER, PORTFOLIO_MERCHANT
from ecommerce_agent.portfolio.identity import PortfolioIdentityService
from ecommerce_agent.portfolio.web import install_portfolio_web, require_portfolio_login_navigation


class EntryMarkup(HTMLParser):
    def __init__(self, page: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []
        self.feed(page)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data: str) -> None:
        self.text.append(data)


@pytest.mark.asyncio
async def test_portfolio_identity_issues_only_allowlisted_personas_and_binds_csrf() -> None:
    service = PortfolioIdentityService(
        origin="http://127.0.0.1:8002", key=b"k" * 32,
        now=lambda: datetime(2026, 9, 16, 8, tzinfo=UTC),
    )
    assert service.session_cookie_name == "portfolio_demo_session"
    assert service.cookie_secure is False
    customer = service.issue("customer")
    merchant = service.issue("merchant")
    assert (await service.get_session(customer)).session.actor == PORTFOLIO_CUSTOMER
    assert (await service.get_session(merchant)).session.actor == PORTFOLIO_MERCHANT
    context = await service.get_session(customer)
    assert await service.verify_write(customer, context.csrf_token) == context
    with pytest.raises(IdentityError):
        await service.verify_write(customer, "x" * 43)
    with pytest.raises(IdentityError):
        service.issue("catalog_manager")
    await service.logout(customer, context.csrf_token)
    with pytest.raises(IdentityError) as expired:
        await service.get_session(customer)
    assert expired.value.code == "SESSION_EXPIRED"


@pytest.mark.asyncio
async def test_portfolio_write_rejects_non_ascii_csrf_without_losing_the_session() -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    handle = await service.issue_session("customer")
    with pytest.raises(IdentityError) as denied:
        await service.verify_write(handle, "é" * 43)
    assert denied.value.code == "REQUEST_FORBIDDEN"
    assert (await service.get_session(handle)).session.actor == PORTFOLIO_CUSTOMER


def test_portfolio_configuration_is_rejected_in_production() -> None:
    with pytest.raises(ValueError, match="Portfolio Demo"):
        Settings(
            environment=AppEnvironment.PRODUCTION,
            portfolio_demo_origin="http://127.0.0.1:8002",
            portfolio_demo_session_key=SecretStr("a" * 43),
        )


def test_portfolio_factory_rejects_real_channel_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("APP_ENV", "portfolio-demo")
    settings = Settings(
        environment=AppEnvironment.DEMO,
        database_url=SecretStr("postgresql+asyncpg://portfolio:demo@localhost/portfolio"),
        demo_provider="deterministic",
        portfolio_demo_origin="http://127.0.0.1:8002",
        portfolio_demo_session_key=SecretStr("a" * 64),
        wechatpay_api_v3_key=SecretStr("real-channel-secret"),
    )
    with pytest.raises(bootstrap.BootstrapConfigurationError, match="Portfolio Demo"):
        create_portfolio_demo_app(settings=settings)


def test_portfolio_factory_accepts_server_only_deepseek_flash_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    monkeypatch.setenv("APP_ENV", "portfolio-demo")
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>workspace</title>")
    settings = Settings(
        environment=AppEnvironment.DEMO,
        database_url=SecretStr("postgresql+asyncpg://portfolio:demo@localhost/portfolio"),
        demo_provider="deepseek",
        portfolio_demo_origin="http://127.0.0.1:8002",
        portfolio_demo_session_key=SecretStr("a" * 64),
        portfolio_deepseek_api_key=SecretStr("private-test-key"),
        demo_static_dir=str(tmp_path),
    )
    app = create_portfolio_demo_app(settings=settings)
    assert app.title == "E-commerce Agent Portfolio Demo"


def test_portfolio_login_accepts_only_same_origin_user_navigation() -> None:
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    headers = [
        (b"host", b"127.0.0.1:8002"),
        (b"origin", b"null"),
        (b"sec-fetch-site", b"same-origin"),
        (b"sec-fetch-mode", b"navigate"),
        (b"sec-fetch-dest", b"document"),
        (b"sec-fetch-user", b"?1"),
    ]
    require_portfolio_login_navigation(
        Request({"type": "http", "method": "POST", "headers": headers}), service
    )
    headers[2] = (b"sec-fetch-site", b"cross-site")
    with pytest.raises(IdentityError):
        require_portfolio_login_navigation(
            Request({"type": "http", "method": "POST", "headers": headers}), service
        )


def test_portfolio_entry_uses_csp_compatible_styles(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>workspace</title>")
    app = FastAPI()
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    install_portfolio_web(app, directory=tmp_path, identity=service)

    with TestClient(app, base_url="http://127.0.0.1:8002") as client:
        entry = client.get("/demo")
        stylesheet = client.get("/demo/landing.css")
        metadata = client.get("/demo/meta")

    assert entry.status_code == 200
    assert '<link rel="stylesheet" href="/demo/landing.css">' in entry.text
    assert "<style" not in entry.text
    assert "style-src 'self'" in entry.headers["content-security-policy"]
    assert stylesheet.status_code == 200
    assert stylesheet.headers["content-type"].startswith("text/css")
    assert metadata.json() == {
        "portfolio_demo": True,
        "data": "synthetic",
        "checkout_payment_mode": "synthetic_auto",
        "external_calls": "disabled-or-simulated",
        "images": "local-assets-only",
        "oidc": "disabled",
    }


@pytest.mark.parametrize(("role", "username"), [("customer", "linxiao"), ("merchant", "zhouning")])
@pytest.mark.parametrize("provider", ["deterministic", "deepseek"])
def test_portfolio_entry_shares_shangshu_brand_and_keeps_role_login(
    tmp_path: Path,
    role: Literal["customer", "merchant"],
    username: str,
    provider: Literal["deterministic", "deepseek"],
) -> None:
    (tmp_path / "assets").mkdir()
    app = FastAPI()
    identity = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    install_portfolio_web(app, directory=tmp_path, identity=identity, model_provider=provider)
    with TestClient(app, base_url=identity.origin) as client:
        response = client.get(f"/demo?role={role}")
    assert response.status_code == 200
    page = EntryMarkup(response.text)
    visible = " ".join(page.text)
    assert "<title>商枢</title>" in response.text
    assert "商枢" in page.text
    assert any(
        tag == "img" and attrs.get("src") == "/assets/shangshu-mark.svg"
        for tag, attrs in page.tags
    )
    assert any(
        tag == "link" and attrs.get("rel") == "icon"
        and attrs.get("href") == "/assets/shangshu-mark.svg"
        for tag, attrs in page.tags
    )
    if role == "merchant":
        assert "经营有序，增长有据" in visible  # noqa: RUF001 -- exact approved brand tagline.
    assert "本地作品集演示" not in visible
    assert not any(attrs.get("class") == "demo-note" for _, attrs in page.tags)
    assert not any(attrs.get("class") == "account-hint" for _, attrs in page.tags)
    assert "demo2026" not in visible
    assert any(
        tag == "input" and attrs.get("name") == "username" and attrs.get("value") == username
        for tag, attrs in page.tags
    )
    assert any(
        tag == "input" and attrs.get("name") == "password" and attrs.get("value") == "demo2026"
        for tag, attrs in page.tags
    )
    assert any(
        tag == "form" and attrs.get("action") == f"/demo/login/{role}"
        and attrs.get("method") == "post"
        for tag, attrs in page.tags
    )
    for name in ("username", "password"):
        assert any(tag == "input" and attrs.get("name") == name for tag, attrs in page.tags)
    for persona in ("customer", "merchant"):
        assert any(
            tag == "a" and attrs.get("href") == f"/demo?role={persona}"
            and (attrs.get("aria-current") == "page") == (role == persona)
            for tag, attrs in page.tags
        )


def test_portfolio_login_requires_matching_demo_account_and_role(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<!doctype html><title>workspace</title>")
    app = FastAPI()
    service = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    install_portfolio_web(app, directory=tmp_path, identity=service)
    headers = {"origin": service.origin}

    with TestClient(app, base_url=service.origin) as client:
        landing = client.get("/demo?role=merchant")
        assert 'name="username"' in landing.text
        assert 'name="password"' in landing.text
        assert 'action="/demo/login/merchant"' in landing.text
        assert "商家登录" in landing.text

        invalid = client.post(
            "/demo/login/merchant",
            data={"username": "linxiao", "password": "demo2026"},
            headers=headers, follow_redirects=False,
        )
        assert invalid.status_code == 401
        assert "账号或密码不正确" in invalid.text
        assert service.session_cookie_name not in invalid.headers.get("set-cookie", "")

        merchant = client.post(
            "/demo/login/merchant",
            data={"username": "zhouning", "password": "demo2026"},
            headers=headers, follow_redirects=False,
        )
        assert merchant.status_code == 303
        assert merchant.headers["location"] == "/demo/app"
        assert service.session_cookie_name in merchant.headers["set-cookie"]
        assert "HttpOnly" in merchant.headers["set-cookie"]
        assert "SameSite=strict" in merchant.headers["set-cookie"]

        customer = client.post(
            "/demo/login/customer",
            data={"username": "linxiao", "password": "demo2026"},
            headers=headers, follow_redirects=False,
        )
        assert customer.status_code == 303
        assert service.session_cookie_name in customer.headers["set-cookie"]
