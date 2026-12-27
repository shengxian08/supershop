"""Public Demo mode metadata and bounded, same-origin static delivery only."""

# Fixed Chinese notices intentionally use native punctuation.
# ruff: noqa: RUF001

from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict
from starlette.datastructures import MutableHeaders
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; font-src 'self'; object-src 'none'; base-uri 'none'; "
    "frame-ancestors 'none'; form-action 'self'"
)
_NOTICES = {
    "deterministic": "离线确定性演示，不代表真实模型效果。仅支持页面中的演示问题。",
    "openai": "真实 OpenAI 模式，调用可能产生费用。此演示仅用于本地运行。",
}


class DemoConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    environment: Literal["development", "demo"]
    provider: Literal["deterministic", "openai"]
    deterministic: bool
    notice: str


class DemoSecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def safe_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = _CSP
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                # Config, history, chat, HTML and errors must never be cached.
                headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, safe_send)


def validate_static_directory(directory: Path) -> Path:
    root = directory.resolve(strict=True)
    index = (root / "index.html").resolve(strict=True)
    assets = (root / "assets").resolve(strict=True)
    if (
        not root.is_dir() or not index.is_file() or not assets.is_dir()
        or not index.is_relative_to(root) or not assets.is_relative_to(root)
    ):
        raise ValueError("Invalid Demo static directory")
    return root


def install_demo_http(
    app: FastAPI, *, static_directory: Path,
    environment: Literal["development", "demo"],
    provider: Literal["deterministic", "openai"],
) -> None:
    config = DemoConfig(
        environment=environment, provider=provider,
        deterministic=provider == "deterministic", notice=_NOTICES[provider],
    )

    @app.get("/demo/config", response_model=DemoConfig)
    async def demo_config() -> DemoConfig:
        return config

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(static_directory / "index.html", media_type="text/html")

    app.mount("/assets", StaticFiles(directory=static_directory / "assets"), name="demo-assets")
    app.add_middleware(DemoSecurityHeaders)
