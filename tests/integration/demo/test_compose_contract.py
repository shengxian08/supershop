import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.integration


def test_demo_compose_resolves_explicit_migration_seed_and_isolated_runtime() -> None:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ECOMMERCE_", "POSTGRES_", "APP_ENV"))
    }
    environment["POSTGRES_PASSWORD"] = "compose-contract-only-password"
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "ecommerce-agent-demo-contract",
            "--profile",
            "demo",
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
    config = json.loads(result.stdout)
    services = config["services"]
    assert "app-demo" in services
    app = services["app-demo"]
    assert app["build"]["target"] == "demo"
    assert app["ports"][0]["host_ip"] == "127.0.0.1"
    assert app["depends_on"]["demo-seed-b"]["condition"] == "service_completed_successfully"
    assert (
        services["demo-seed-b"]["depends_on"]["demo-seed-a"]["condition"]
        == "service_completed_successfully"
    )
    assert (
        services["demo-seed-a"]["depends_on"]["demo-migrate"]["condition"]
        == "service_completed_successfully"
    )
    assert services["demo-migrate"]["depends_on"]["demo-postgres"]["condition"] == "service_healthy"
    assert services["demo-migrate"]["command"] == ["alembic", "upgrade", "head"]
    for name in ["demo-seed-a", "demo-seed-b"]:
        assert services[name]["command"][:3] == [
            "python",
            "scripts/seed_demo_data.py",
            "--tenant-id",
        ]
    assert services["demo-seed-a"]["command"][3] != services["demo-seed-b"]["command"][3]
    assert app["environment"]["ECOMMERCE_AGENT_DEMO_PROVIDER"] == "deterministic"
    assert app["environment"].get("ECOMMERCE_AGENT_OPENAI_MODEL") is None
    assert "@demo-postgres:" in app["environment"]["ECOMMERCE_AGENT_DATABASE_URL"]
    assert not services["demo-postgres"].get("ports")
    assert (
        services["demo-postgres"]["volumes"][0]["source"]
        != services["postgres"]["volumes"][0]["source"]
    )
    assert not app["build"].get("args")
    assert not app["build"].get("secrets")
    assert "ecommerce_agent.entrypoints.demo:create_app" in app["command"]
    assert "--no-access-log" in app["command"]
    assert app["healthcheck"]["test"]
    assert set(app["networks"]) == {"demo"}
    assert set(services["demo-postgres"]["networks"]) == {"demo"}
    for name in ["demo-postgres", "demo-migrate", "demo-seed-a", "demo-seed-b", "app-demo"]:
        assert services[name]["labels"]["com.ecommerce-agent.purpose"] == "interactive-demo"


def test_demo_image_is_a_separate_nonroot_target_with_runtime_only_static_artifacts() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "AS frontend-build" in dockerfile
    assert "FROM runtime AS demo" in dockerfile
    assert "COPY --from=frontend-build /frontend/dist /app/frontend/dist" in dockerfile
    assert "FROM runtime AS final" in dockerfile
    assert "USER app" in dockerfile
    assert "ARG ECOMMERCE_AGENT_OPENAI_API_KEY" not in dockerfile
    assert "ENV ECOMMERCE_AGENT_OPENAI_API_KEY" not in dockerfile


@pytest.mark.parametrize("missing", ["key", "model", None])
def test_real_model_overlay_requires_explicit_server_runtime_credentials(
    missing: str | None,
) -> None:
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ECOMMERCE_", "POSTGRES_", "APP_ENV", "COMPOSE_"))
    }
    environment["POSTGRES_PASSWORD"] = "compose-contract-only-password"
    if missing != "key":
        environment["ECOMMERCE_AGENT_OPENAI_API_KEY"] = "compose-only-synthetic-key"
    if missing != "model":
        environment["ECOMMERCE_AGENT_OPENAI_MODEL"] = "compose-only-model"
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            "compose.yaml",
            "-f",
            "compose.demo-openai.yaml",
            "-p",
            "ecommerce-agent-demo-contract",
            "--profile",
            "demo",
            "config",
            "--format",
            "json",
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=20,
    )
    if missing is not None:
        assert result.returncode != 0
        return
    assert result.returncode == 0
    app = json.loads(result.stdout)["services"]["app-demo"]
    assert app["environment"]["ECOMMERCE_AGENT_DEMO_PROVIDER"] == "openai"
    assert app["environment"]["ECOMMERCE_AGENT_OPENAI_API_KEY"] == "compose-only-synthetic-key"
    assert app["environment"]["ECOMMERCE_AGENT_OPENAI_MODEL"] == "compose-only-model"
    assert not app["build"].get("args")
    assert not app["build"].get("secrets")
