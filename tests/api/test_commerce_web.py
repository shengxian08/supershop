from pathlib import Path

import httpx
import pytest

from ecommerce_agent.bootstrap import BootstrapConfigurationError, create_production_app
from tests.test_browser_identity_configuration import browser_values
from tests.test_production_bootstrap import production_settings


@pytest.mark.asyncio
async def test_production_static_app_has_browser_security_headers_and_no_demo(
    tmp_path: Path,
) -> None:
    (tmp_path / "index.html").write_text('<html><body>Commerce</body></html>', encoding="utf-8")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets/app.js").write_text('"use strict";', encoding="utf-8")
    app = create_production_app(settings=production_settings(
        **browser_values(), web_static_dir=str(tmp_path),
    ))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://test",
    ) as client:
        response = await client.get("/app")
        assert response.status_code == 200 and "Commerce" in response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        csp = response.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "script-src 'self'" in csp
        assert "unsafe-inline" not in csp
        assert (await client.get("/assets/app.js")).status_code == 200
        assert (await client.get("/demo/config")).status_code == 404
        assert (await client.get("/assets/../index.html")).status_code == 404
        assert (await client.get("/")).headers["location"] == "/app"


def test_production_static_directory_validation_drops_original_paths(tmp_path: Path) -> None:
    with pytest.raises(BootstrapConfigurationError) as caught:
        create_production_app(settings=production_settings(
            **browser_values(), web_static_dir=str(tmp_path / "PRIVATE-MISSING"),
        ))
    assert "PRIVATE-MISSING" not in str(caught.value)
    assert caught.value.__context__ is None
