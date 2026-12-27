import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.integration


def test_portfolio_compose_is_loopback_isolated_and_orders_migration_seed_app() -> None:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ECOMMERCE_", "POSTGRES_", "PORTFOLIO_", "APP_ENV"))
    }
    environment.update(
        {
            "PORTFOLIO_POSTGRES_PASSWORD": "contract-only-password",
            "PORTFOLIO_DEMO_SESSION_KEY": "a" * 64,
            "PORTFOLIO_DEMO_WORKSPACE_ID": "contract-workspace",
            "PORTFOLIO_DEMO_PORT": "8002",
        }
    )
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "compose.portfolio-demo.yaml",
            "-p",
            "ecommerce-agent-portfolio-contract",
            "config",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    services = json.loads(result.stdout)["services"]
    app = services["portfolio-app"]
    seed = services["portfolio-seed"]
    for configured in (app, seed):
        assert (
            configured["environment"]["ECOMMERCE_AGENT_IMAGE_STORAGE_DIR"]
            == "/var/lib/ecommerce/portfolio-images"
        )
        assert any(
            mount["source"] == "portfolio_demo_images"
            and mount["target"] == "/var/lib/ecommerce/portfolio-images"
            for mount in configured["volumes"]
        )

    assert app["build"]["target"] == "portfolio-demo"
    assert app["ports"][0]["host_ip"] == "127.0.0.1"
    assert app["depends_on"]["portfolio-seed"]["condition"] == "service_completed_successfully"
    assert (
        services["portfolio-seed"]["depends_on"]["portfolio-migrate"]["condition"]
        == "service_completed_successfully"
    )
    assert services["portfolio-migrate"]["command"] == ["alembic", "upgrade", "head"]
    assert services["portfolio-seed"]["command"] == [
        "python",
        "scripts/seed_portfolio_demo.py",
    ]
    assert app["environment"]["APP_ENV"] == "portfolio-demo"
    assert app["environment"]["ECOMMERCE_AGENT_DEMO_PROVIDER"] == "deterministic"
    assert app["environment"]["ECOMMERCE_AGENT_PORTFOLIO_DEEPSEEK_API_KEY"] == ""
    assert app["environment"].get("ECOMMERCE_AGENT_OPENAI_API_KEY") is None
    assert app["environment"].get("ECOMMERCE_AGENT_AUTH_ISSUER") is None
    assert not services["portfolio-postgres"].get("ports")
    assert set(app["networks"]) == {"portfolio-demo"}
    for service in services.values():
        assert service["labels"]["com.ecommerce-agent.purpose"] == "portfolio-demo"


def test_portfolio_docker_target_keeps_the_existing_commerce_target() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM demo AS portfolio-demo" in dockerfile
    assert "ecommerce_agent.entrypoints.portfolio_demo:create_app" in dockerfile
    assert "FROM runtime AS commerce-web" in dockerfile
    assert "ecommerce_agent.entrypoints.commerce:create_app" in dockerfile


def test_portfolio_verifier_forwards_and_restores_the_selected_browser_port() -> None:
    verifier = (ROOT / "scripts" / "verify_portfolio_demo.ps1").read_text(encoding="utf-8")
    assert '$env:PORTFOLIO_BASE_URL = "http://127.0.0.1:$Port"' in verifier
    assert "Test-Path Env:PORTFOLIO_BASE_URL" in verifier
    assert "Remove-Item Env:PORTFOLIO_BASE_URL" in verifier


def test_installed_wheel_contains_every_demo_image(tmp_path: Path) -> None:
    import sys
    import zipfile

    from ecommerce_agent.portfolio.catalog_seed import PRODUCTS

    subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "wheel",
            ".",
            "--no-deps",
            "--no-build-isolation",
            "--wheel-dir",
            str(tmp_path),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    wheel = next(tmp_path.glob("*.whl"))
    with zipfile.ZipFile(wheel) as archive:
        for product in PRODUCTS:
            if not product.has_image:
                continue
            assert (
                archive.read("ecommerce_agent/portfolio/assets/" + product.image_file)
                == product.image_path.read_bytes()
            )
