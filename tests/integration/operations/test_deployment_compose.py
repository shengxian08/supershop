import json
import os
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[3]


def test_compose_uses_separate_file_credentials_and_gated_private_storage(tmp_path: Path) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("COMPOSE_", "COMMERCE_"))
    }
    env["COMMERCE_SECRETS_DIR"] = str(tmp_path)
    empty = tmp_path / "empty.env"
    empty.write_text("", encoding="utf-8")
    result = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "commerce-config-test",
            "--env-file",
            str(empty),
            "-f",
            str(ROOT / "compose.commerce.yaml"),
            "--profile",
            "operations",
            "config",
            "--format",
            "json",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    config = json.loads(result.stdout)
    app = config["services"]["web"]
    assert app["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert {secret["source"] for secret in app["secrets"]} == {
        "commerce_database",
        "commerce_application",
    }
    assert app["read_only"] and app["user"] == "10001:10001"
    assert app["cap_drop"] == ["ALL"]
    assert app["tmpfs"] == ["/tmp:rw,noexec,nosuid,size=256m,mode=1777"]
    assert app["ports"][0]["host_ip"] == "127.0.0.1"
    assert app["volumes"][0]["target"] == "/var/lib/ecommerce/images"
    assert not config["services"]["postgres"].get("ports")
    assert config["networks"]["database"]["internal"]
    assert {secret["source"] for secret in config["services"]["migrate"]["secrets"]} == {
        "commerce_admin_database",
        "commerce_database",
    }
    assert {secret["source"] for secret in config["services"]["ops"]["secrets"]} == {
        "commerce_admin_database",
        "commerce_checkpoint_key",
    }
    assert "commerce_application" not in json.dumps(config["services"]["ops"])
