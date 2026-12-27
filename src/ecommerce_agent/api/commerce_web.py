"""Same-origin production web delivery, independent of Demo identity and configuration."""

from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI
from starlette.datastructures import MutableHeaders
from starlette.responses import FileResponse, RedirectResponse
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send


def validate_web_directory(directory: str) -> Path:
    root = Path(directory).resolve(strict=True)
    index = (root / "index.html").resolve(strict=True)
    assets = (root / "assets").resolve(strict=True)
    if (
        not root.is_dir() or not index.is_file() or not assets.is_dir()
        or not index.is_relative_to(root) or not assets.is_relative_to(root)
    ):
        raise ValueError("Invalid web directory.")
    return root


class CommerceWebHeaders:
    def __init__(self, app: ASGIApp, authorization_origin: str) -> None:
        self.app = app
        self.csp = (
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; "
            "img-src 'self' data:; font-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self' " + authorization_origin
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def secure_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Content-Security-Policy"] = self.csp
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "no-referrer"
                headers["Cache-Control"] = "no-store"
            await send(message)
        await self.app(scope, receive, secure_send)


def install_commerce_web(
    app: FastAPI, *, directory: Path, authorization_endpoint: str,
) -> None:
    # The caller supplies an already validated, explicit OIDC HTTPS endpoint.
    parsed = urlsplit(authorization_endpoint)
    origin = f"{parsed.scheme}://{parsed.netloc}"

    @app.get("/", include_in_schema=False)
    async def root() -> RedirectResponse:
        return RedirectResponse("/app", status_code=307)

    @app.get("/app", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(directory / "index.html", media_type="text/html")

    app.mount("/assets", StaticFiles(directory=directory / "assets"), name="commerce-assets")
    app.add_middleware(CommerceWebHeaders, authorization_origin=origin)
