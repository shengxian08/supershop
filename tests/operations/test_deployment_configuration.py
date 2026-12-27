import json
import os
from pathlib import Path

import pytest

from ecommerce_agent.operations.deployment.configuration import (
    DeploymentError,
    load_settings,
    read_secret,
)


def config() -> dict[str, object]:
    return {
        "openai_api_key": "PRIVATE_MODEL_KEY",
        "openai_model": "configured-model",
        "auth_issuer": "https://issuer.example.test",
        "auth_audience": "commerce-api",
        "auth_jwks_url": "https://issuer.example.test/jwks",
        "auth_browser_client_id": "commerce-browser",
        "auth_browser_client_secret": "PRIVATE_OIDC",
        "auth_browser_origin": "https://shop.example.test",
        "auth_browser_authorization_url": "https://issuer.example.test/authorize",
        "auth_browser_token_url": "https://issuer.example.test/token",
        "auth_browser_csrf_key": "a" * 64,
    }


def secrets(root: Path, payload: dict[str, object] | None = None) -> None:
    (root / "commerce_database").write_text(
        "postgresql+asyncpg://commerce_runtime:PRIVATE_DATABASE@postgres/commerce\n",
        encoding="utf-8",
    )
    (root / "commerce_application").write_text(json.dumps(payload or config()), encoding="utf-8")


def test_closed_file_settings_ignore_environment_and_dotenv(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secrets(tmp_path)
    monkeypatch.chdir(tmp_path)
    # This synthetic sentinel file proves the new entrypoint does not load cwd dotenv.
    (tmp_path / ".env").write_text("UNRECOGNIZED_PRIVATE_DOTENV=must-not-read", encoding="utf-8")
    monkeypatch.setenv("ECOMMERCE_AGENT_OPENAI_API_KEY", "WRONG_ENV_KEY")
    monkeypatch.setenv("ECOMMERCE_AGENT_DEVELOPMENT_TENANT_ID", "invalid-untrusted-env")
    before = dict(os.environ)
    settings = load_settings(
        tmp_path, static_root=str(tmp_path), image_root=str(tmp_path / "images")
    )
    assert (
        settings.openai_api_key
        and settings.openai_api_key.get_secret_value() == "PRIVATE_MODEL_KEY"
    )
    assert settings.environment.value == "production" and settings.development_tenant_id is None
    assert settings.database_url and "PRIVATE_DATABASE" in settings.database_url.get_secret_value()
    assert os.environ == before


@pytest.mark.parametrize(
    "field", ["unknown", "environment", "database_url", "web_static_dir", "demo_provider"]
)
def test_unsupported_or_deployment_owned_fields_fail_closed(tmp_path: Path, field: str) -> None:
    secrets(tmp_path, {**config(), field: "PRIVATE_INJECTED"})
    with pytest.raises(DeploymentError) as error:
        load_settings(tmp_path)
    assert "PRIVATE" not in str(error.value)


@pytest.mark.parametrize(
    "data",
    [b"[]", b'{"x":1,"x":2}', b'{"openai_api_key":NaN}', b"\xff", b"x" * 32769],
    ids=["array", "duplicate", "nonfinite", "encoding", "oversized"],
)
def test_invalid_or_oversized_json_never_leaks(tmp_path: Path, data: bytes) -> None:
    secrets(tmp_path)
    (tmp_path / "commerce_application").write_bytes(data)
    with pytest.raises(DeploymentError):
        load_settings(tmp_path)


def test_secret_must_be_a_bounded_regular_nonempty_file(tmp_path: Path) -> None:
    file = tmp_path / "secret"
    for data in [b"", b"x" * 33, b"\xff"]:
        file.write_bytes(data)
        with pytest.raises(DeploymentError):
            read_secret(file, maximum=32)
    with pytest.raises(DeploymentError):
        read_secret(tmp_path, maximum=32)
    file.write_text(" value\n", encoding="utf-8")
    assert read_secret(file, maximum=32) == "value"
