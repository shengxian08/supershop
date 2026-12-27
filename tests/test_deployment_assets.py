import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import UUID

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey

from ecommerce_agent.core.settings import Settings

ROOT = Path(__file__).resolve().parents[1]


def test_container_and_compose_declare_separate_development_and_production_paths() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")

    assert "USER app" in dockerfile
    assert "entrypoints.development:create_app" in dockerfile
    assert "--no-access-log" in dockerfile
    assert "app-development:" in compose
    assert "app-production:" in compose
    assert "migrate:" in compose
    assert "entrypoints.production:create_app" in compose
    production = compose.split("  app-production:", maxsplit=1)[1]
    assert "ECOMMERCE_AGENT_DEVELOPMENT_TENANT_ID" not in production
    assert "ECOMMERCE_AGENT_DEVELOPMENT_CUSTOMER_ID" not in production


def test_ci_covers_quality_integration_security_import_and_container_gates() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert 'python-version: ["3.12", "3.13", "3.14"]' in workflow
    assert 'pytest -q -m "not integration"' in workflow
    assert "pytest -q -m integration" in workflow
    assert "alembic check" in workflow
    assert "test_production_bootstrap.py" in workflow
    assert "test_production_logging.py" in workflow
    assert "docker build --pull=false -t enterprise-ecommerce-agent:phase2a ." in workflow
    assert "Smoke image import as its non-root runtime user" in workflow


def test_development_jwt_generator_outputs_an_ephemeral_verifiable_fixture() -> None:
    output = subprocess.run(
        [sys.executable, "scripts/generate_dev_jwt.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    fixture = json.loads(output.stdout)

    token = fixture["token"]
    public_key = jwt.algorithms.RSAAlgorithm.from_jwk(json.dumps(fixture["jwks"]["keys"][0]))
    assert isinstance(public_key, RSAPublicKey)
    claims = jwt.decode(
        token,
        public_key,
        algorithms=["RS256"],
        audience=fixture["audience"],
        issuer=fixture["issuer"],
    )
    assert UUID(claims["tenant_id"])
    assert UUID(claims["customer_id"])
    assert claims["sub"].startswith("dev-")
    assert "BEGIN" not in output.stdout


def test_maintenance_script_exposes_a_bounded_explicit_command() -> None:
    command = [sys.executable, "scripts/prune_expired_sessions.py", "--help"]
    output = subprocess.run(
        command,
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "--retention-days" in output.stdout
    assert "--limit" in output.stdout


@pytest.mark.parametrize("endpoint", ["", "  "])
def test_blank_optional_otlp_environment_disables_export(endpoint: str) -> None:
    assert (
        Settings(telemetry_otlp_endpoint=endpoint).telemetry_otlp_endpoint is None
    )


def test_retention_cli_fails_closed_without_echoing_invalid_database_configuration() -> None:
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("ECOMMERCE_AGENT_")
    }
    environment["ECOMMERCE_AGENT_DATABASE_URL"] = (
        "postgresql+asyncpg://u:p@localhost:private-db-port-sentinel/app"
    )
    result = subprocess.run(
        [sys.executable, "scripts/prune_expired_sessions.py"],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "private-db-port-sentinel" not in result.stdout + result.stderr
    assert "Traceback" not in result.stderr
    assert "pruned_sessions=" not in result.stdout
