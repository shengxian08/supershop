"""The teaching entry is served only by the local portfolio composition."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from ecommerce_agent.api.commerce_web import install_commerce_web
from ecommerce_agent.portfolio.identity import PortfolioIdentityService
from ecommerce_agent.portfolio.web import install_portfolio_web


def test_portfolio_serves_learning_entry_with_existing_web_headers(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    markup = '<!doctype html><html><title>workspace</title><div id="root"></div></html>'
    (tmp_path / "index.html").write_text(markup, encoding="utf-8")
    app = FastAPI()
    identity = PortfolioIdentityService(origin="http://127.0.0.1:8002", key=b"k" * 32)
    install_portfolio_web(app, directory=tmp_path, identity=identity)
    with TestClient(app, base_url=identity.origin) as client:
        response = client.get("/demo/learn")
    assert response.status_code == 200
    assert response.text == markup
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"


def test_production_commerce_composition_has_no_learning_route(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html></html>", encoding="utf-8")
    app = FastAPI()
    install_commerce_web(app, directory=tmp_path, authorization_endpoint="https://identity.example/authorize")
    with TestClient(app) as client:
        assert client.get("/demo/learn").status_code == 404
        assert client.get("/learn").status_code == 404
