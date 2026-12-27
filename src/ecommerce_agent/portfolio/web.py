"""Loopback-only web entry and synthetic persona selection for the portfolio Demo."""
# ruff: noqa: RUF001, E501

import hmac
from collections.abc import Mapping
from contextlib import suppress
from html import escape
from pathlib import Path
from typing import Literal
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.staticfiles import StaticFiles

from ecommerce_agent.api.commerce_web import CommerceWebHeaders
from ecommerce_agent.api.identity import browser_cookie
from ecommerce_agent.identity.contracts import IdentityError
from ecommerce_agent.portfolio.identity import PortfolioIdentityService
from ecommerce_agent.security.authentication import AuthenticationError

_ENTRY = """<!doctype html>
<html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>商枢</title><link rel="icon" type="image/svg+xml" href="/assets/shangshu-mark.svg"><link rel="stylesheet" href="/demo/landing.css">
</head><body><div class="login-shell"><header class="login-header"><a class="wordmark" href="/demo"><img class="wordmark-symbol" src="/assets/shangshu-mark.svg" width="32" height="32" alt="" aria-hidden="true"><span class="wordmark-copy"><strong>商枢</strong>__BRAND_TAGLINE__</span></a></header>
<main class="login-layout"><section class="story" aria-label="商城介绍"><div class="story-copy"><p class="story-index">01 / 02 · 日常精选</p><h1>好物与好生意，<br>从这里开始。</h1><p>为顾客找到喜欢的商品，也让商家把每一次经营决策看得更清楚。</p></div><p class="story-caption">为日常挑一件真正喜欢的</p></section>
<section class="login-content"><div class="login-form-wrap"><div class="login-intro"><p class="section-index">选择你的工作空间</p><h2>欢迎回来</h2><p>使用本地演示账号，体验完整的顾客或商家流程。</p></div>
<nav class="role-switch" aria-label="登录身份"><a href="/demo?role=customer" class="__CUSTOMER_CLASS__" __CUSTOMER_CURRENT__><strong>顾客登录</strong><span>浏览、购买与售后</span></a><a href="/demo?role=merchant" class="__MERCHANT_CLASS__" __MERCHANT_CURRENT__><strong>商家登录</strong><span>商品、订单与运营</span></a></nav>
<form class="login-form" method="post" action="/demo/login/__ROLE__"><h3>__ROLE_TITLE__</h3><p class="role-description">__ROLE_DESCRIPTION__</p>
<label for="username">账号</label><input id="username" name="username" autocomplete="username" maxlength="64" required value="__USERNAME__" placeholder="输入演示账号">
<label for="password">密码</label><input id="password" name="password" type="password" autocomplete="current-password" maxlength="64" required value="demo2026" placeholder="输入演示密码">
__ERROR__<button type="submit">登录__ROLE_BUTTON__ <span aria-hidden="true">→</span></button></form>
</div></section></main></div></body></html>"""

_ENTRY_CSS = """:root{font-family:system-ui,-apple-system,"Microsoft YaHei","Noto Sans SC",sans-serif;color:#293241;background:#f8f8f6;font-synthesis:none}*{box-sizing:border-box}body{margin:0}a{color:inherit;text-decoration:none}button,input{font:inherit}a:focus-visible,button:focus-visible,input:focus-visible{outline:2px solid #2563eb;outline-offset:3px}.login-shell{min-height:100dvh}.login-header{height:76px;padding:0 clamp(22px,3.3vw,60px);display:flex;align-items:center;justify-content:space-between;border-bottom:1px solid #e5e7eb;background:#ffffff}.login-header>span{font-size:13px;color:#737b87;letter-spacing:.08em}.wordmark{font-size:23px;font-weight:750;letter-spacing:-.04em}.wordmark-symbol{color:#334155;font-size:18px;margin-right:12px}.login-layout{min-height:calc(100dvh - 76px);display:grid;grid-template-columns:minmax(0,1.05fr) minmax(430px,.95fr)}.story{position:relative;display:flex;flex-direction:column;justify-content:space-between;min-height:600px;padding:clamp(36px,5vw,88px);color:#f7f8f2;text-shadow:0 1px 3px rgba(12,16,22,.65),0 3px 14px rgba(12,16,22,.3);background:#343a40 url('/assets/login-store-interior.png') center/cover no-repeat;isolation:isolate}.story:before{content:"";position:absolute;inset:0;z-index:-1;background:linear-gradient(90deg,rgba(20,24,30,.4),rgba(20,24,30,.13) 55%,rgba(20,24,30,0) 88%)}.story-copy{max-width:580px}.story-index,.section-index{font-size:12px;font-weight:700;letter-spacing:.15em}.story h1{margin:44px 0 18px;font-family:"Noto Serif SC","Songti SC",SimSun,serif;font-size:clamp(40px,4.1vw,68px);font-weight:600;line-height:1.32;letter-spacing:-.045em}.story-copy>p:last-child{max-width:410px;font-size:17px;line-height:1.85}.story-caption{font-size:13px;letter-spacing:.12em}.login-content{display:flex;align-items:center;justify-content:center;padding:45px clamp(28px,4vw,74px)}.login-form-wrap{width:min(100%,510px)}.login-intro h2{margin:14px 0 8px;font-family:"Noto Serif SC","Songti SC",SimSun,serif;font-size:42px;font-weight:600}.login-intro>p:last-child,.role-description{color:#6b7280;font-size:14px;line-height:1.7}.section-index{color:#64748b}.role-switch{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin:34px 0 28px}.role-switch a{min-height:82px;display:flex;flex-direction:column;justify-content:center;gap:5px;padding:14px 18px;border:1px solid #d5d9df;border-radius:6px;background:#ffffff}.role-switch a:hover{border-color:#94a3b8}.role-switch a.active{border-color:#334155;background:#eef1f5;box-shadow:inset 0 0 0 1px #334155}.role-switch strong{font-size:17px}.role-switch span{color:#6b7280;font-size:12px}.login-form h3{margin:0;font-size:21px}.role-description{margin:6px 0 22px}.login-form label{display:block;margin:17px 0 7px;font-size:14px;font-weight:650}.login-form input{display:block;width:100%;height:49px;padding:11px 13px;border:1px solid #cbd5e1;border-radius:5px;background:#ffffff;color:#293241;font-size:15px}.login-form input:focus{border-color:#334155}.account-hint{display:flex;flex-wrap:wrap;gap:6px;margin:12px 0 20px;color:#6b7280;font-size:13px}.account-hint strong{color:#334155;font-weight:650}.login-error{margin:0 0 14px;padding:11px 13px;border-left:3px solid #b14f3c;background:#fbefeb;color:#8f3529;font-size:14px}.login-form button{width:100%;height:52px;display:flex;align-items:center;justify-content:center;gap:12px;border:0;border-radius:5px;background:#2563eb;color:white;font-size:16px;font-weight:650;cursor:pointer}.login-form button:hover{background:#1d4ed8}.login-form button span{font-size:22px;font-weight:400}@media(max-width:900px){.login-layout{grid-template-columns:1fr}.story{min-height:260px;padding:30px;background-position:center 52%}.story h1{margin:20px 0 8px;font-size:38px}.story-copy>p:last-child{font-size:14px}.story-caption{display:none}.login-content{padding:36px 22px 50px}}@media(max-width:480px){.login-header{height:62px;padding:0 17px}.wordmark{font-size:19px}.login-header>span{font-size:11px}.story{min-height:210px;padding:20px}.story h1{font-size:30px}.story-copy>p:last-child{font-size:13px}.login-content{padding:24px 17px 38px}.login-intro h2{font-size:34px}.role-switch{margin:24px 0 22px;gap:7px}.role-switch a{min-height:73px;padding:11px}.role-switch strong{font-size:15px}.role-switch span{font-size:11px}}"""

# On a phone, put the account form and its submit action ahead of decorative copy.
_ENTRY_CSS += """@media(max-width:480px){
  .story{height:145px;min-height:0;padding:14px 18px;justify-content:center}
  .story-index,.story-copy>p:last-child{display:none}
  .story h1{margin:0;font-size:27px;line-height:1.25}
  .login-content{padding-top:18px}
  .login-intro h2{margin:7px 0 3px;font-size:30px}
  .login-intro>p:last-child{font-size:12px}
  .role-switch{margin:16px 0 17px}
  .role-switch a{min-height:64px}
  .role-description{margin:3px 0 10px;font-size:12px}
  .login-form label{margin:11px 0 5px}
  .login-form input{height:44px}
  .account-hint{margin:9px 0 15px}
  .login-form button{height:48px}
}"""

_ENTRY_CSS += """.wordmark{display:inline-flex;align-items:center;gap:11px}
.wordmark-symbol{display:block;width:32px;height:32px;margin:0;flex:none;object-fit:contain}
.wordmark-copy{display:flex;flex-direction:column;gap:4px;line-height:1.15}
.wordmark-copy strong{color:#17334e;font-weight:750}
.wordmark-tagline{color:#617688;font-size:11px;font-weight:400;letter-spacing:.02em}
@media(max-width:480px){
  .wordmark{gap:9px}
  .wordmark-symbol{width:28px;height:28px}
  .wordmark-copy{gap:3px}
  .wordmark-tagline{font-size:10px}
}"""


_ENTRY_CSS += "\n.login-form button{margin-top:20px}"
_ENTRY_CSS += """
.login-form button{background:#2563eb}
.login-form button:hover{background:#1d4ed8}
.login-form button:active{background:#1e40af}
.login-form button:focus-visible{outline-color:#2563eb}
.role-switch a:hover{border-color:#93c5fd;background:#f8fbff}
.role-switch a.active{border-color:#2563eb;background:#eff6ff;box-shadow:inset 0 0 0 1px #2563eb}
.role-switch a:focus-visible{outline-color:#2563eb}
"""


def render_portfolio_entry(
    persona: Literal["customer", "merchant"], *, error: bool = False,
    error_message: str | None = None,
) -> str:
    merchant = persona == "merchant"
    message = error_message
    if message is None and error:
        message = "账号或密码不正确，请核对当前登录身份。"
    replacements = {
        "__BRAND_TAGLINE__": '<span class="wordmark-tagline">经营有序，增长有据</span>'
        if merchant else "",
        "__ROLE__": persona,
        "__ROLE_TITLE__": "商家账号" if merchant else "顾客账号",
        "__ROLE_DESCRIPTION__": "管理商品、履约和售后，核对店铺助手准备的操作。"
        if merchant
        else "挑选商品、查看订单，让购物助手协助处理日常问题。",
        "__ROLE_BUTTON__": "商家工作台" if merchant else "顾客空间",
        "__USERNAME__": "zhouning" if merchant else "linxiao",
        "__CUSTOMER_CLASS__": "active" if not merchant else "",
        "__MERCHANT_CLASS__": "active" if merchant else "",
        "__CUSTOMER_CURRENT__": 'aria-current="page"' if not merchant else "",
        "__MERCHANT_CURRENT__": 'aria-current="page"' if merchant else "",
        "__ERROR__": f'<p class="login-error" role="alert">{escape(message)}</p>'
        if message
        else "",
    }
    page = _ENTRY
    for source, target in replacements.items():
        page = page.replace(source, target)
    return page


def require_portfolio_login_navigation(
    request: Request, identity: PortfolioIdentityService
) -> None:
    origins = request.headers.getlist("origin")
    if origins == [identity.origin]:
        return
    expected_host = urlsplit(identity.origin).netloc
    if not (
        origins == ["null"]
        and request.headers.getlist("host") == [expected_host]
        and request.headers.getlist("sec-fetch-site") == ["same-origin"]
        and request.headers.getlist("sec-fetch-mode") == ["navigate"]
        and request.headers.getlist("sec-fetch-dest") == ["document"]
        and request.headers.getlist("sec-fetch-user") == ["?1"]
    ):
        raise IdentityError("REQUEST_FORBIDDEN")


async def _login_form(request: Request) -> dict[str, list[str]]:
    lengths = request.headers.getlist("content-length")
    length = lengths[0] if lengths else "0"
    if (
        request.headers.get("content-type", "").split(";", 1)[0]
        != "application/x-www-form-urlencoded"
        or len(lengths) > 1
        or not length.isascii()
        or not length.isdecimal()
    ):
        return {}
    with suppress(UnicodeDecodeError, ValueError):
        if int(length) > 512:
            return {}
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 512:
                return {}
            body.extend(chunk)
        return parse_qs(body.decode("utf-8"), keep_blank_values=True, max_num_fields=4)
    return {}


def install_portfolio_web(
    app: FastAPI,
    *,
    directory: Path,
    identity: PortfolioIdentityService,
    model_provider: Literal["deterministic", "deepseek", "openai"] = "deterministic",
    model_name: str | None = None,
    quality_metadata: Mapping[str, object] | None = None,
) -> None:
    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/demo", status_code=307)

    @app.get("/demo", include_in_schema=False)
    async def entry(role: Literal["customer", "merchant"] = "customer") -> HTMLResponse:
        return HTMLResponse(render_portfolio_entry(role))

    @app.get("/demo/landing.css", include_in_schema=False)
    async def entry_styles() -> Response:
        return Response(_ENTRY_CSS, media_type="text/css")

    @app.post("/demo/login/{persona}", include_in_schema=False)
    async def login(request: Request, persona: Literal["customer", "merchant"]) -> Response:
        require_portfolio_login_navigation(request, identity)
        values = await _login_form(request)
        username = values.get("username", [])
        password = values.get("password", [])
        expected_username = "linxiao" if persona == "customer" else "zhouning"
        if not (
            len(username) == len(password) == 1
            and username[0].isascii()
            and password[0].isascii()
            and hmac.compare_digest(username[0], expected_username)
            and hmac.compare_digest(password[0], "demo2026")
        ):
            return HTMLResponse(
                render_portfolio_entry(persona, error=True),
                status_code=401,
            )
        previous_handle = None
        # Correct credentials can recover an unparseable old login cookie.
        with suppress(AuthenticationError):
            previous_handle = browser_cookie(request, identity.session_cookie_name)
        try:
            handle = await identity.issue_session(
                persona, previous_handle=previous_handle,
            )
        except IdentityError as error:
            failures = {
                "CAPACITY_EXCEEDED": (429, "登录会话已达上限，请退出其他会话后重试。"),
                "STORAGE_UNAVAILABLE": (503, "登录服务暂时不可用，请稍后重试。"),
                "PROVIDER_UNAVAILABLE": (503, "登录服务暂时不可用，请稍后重试。"),
            }
            if error.code not in failures:
                raise
            status, message = failures[error.code]
            return HTMLResponse(
                render_portfolio_entry(persona, error_message=message),
                status_code=status,
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )
        response = RedirectResponse("/demo/app", status_code=303)
        response.set_cookie(
            identity.session_cookie_name,
            handle,
            max_age=8 * 60 * 60,
            secure=identity.cookie_secure,
            httponly=True,
            samesite="strict",
            path="/",
        )
        return response

    @app.get("/app", include_in_schema=False)
    async def production_style_entry() -> RedirectResponse:
        return RedirectResponse("/demo", status_code=307)

    @app.get("/demo/learn", include_in_schema=False)
    @app.get("/demo/app", include_in_schema=False)
    async def workspace() -> FileResponse:
        return FileResponse(directory / "index.html", media_type="text/html")

    @app.get("/demo/meta", include_in_schema=False)
    async def metadata() -> dict[str, object]:
        return {
            "portfolio_demo": True,
            "data": "synthetic",
            "checkout_payment_mode": "disabled" if quality_metadata is not None else "synthetic_auto",
            "external_calls": {"deepseek": "deepseek-api", "openai": "dashscope-api"}.get(
                model_provider, "disabled-or-simulated",
            ),
            "images": "local-assets-only",
            "oidc": "disabled",
            **(
                {"model_provider": model_provider, "model": model_name or "deepseek-flash"}
                if model_provider != "deterministic"
                else {}
            ),
            **(quality_metadata or {}),
        }

    app.mount("/assets", StaticFiles(directory=directory / "assets"), name="portfolio-assets")
    app.add_middleware(CommerceWebHeaders, authorization_origin=identity.origin)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
