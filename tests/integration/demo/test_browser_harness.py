"""The private real-stack controller fails closed and cleans its owned resources."""

import importlib.util
import json
import os
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import docker  # type: ignore[import-untyped]
import pytest

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def harness_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "demo_e2e_harness_review", ROOT / "scripts" / "demo_e2e_harness.py",
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("surface", [
    {"span_attributes": [{"tool_name": '{"query":"headphones"}'}]},
    {"logs": json.dumps({"event": '{"price_minor":29900}'}) + "\n"},
    {"logs": json.dumps({"event": json.dumps('{"arguments":{"query":"headphones"}}')})},
    {"metric_labels": [{"status": '{ "observation" : {"price_minor": 29900}}'}]},
    {"logs": json.dumps({"event": "E2E_SYNTHETIC_KEY_91f2"}).replace("E", "\\u0045")},
], ids=["raw-json-in-span", "raw-json-in-log", "double-encoded-log", "spaced-json-label",
        "escaped-secret"])
def test_privacy_scanner_rejects_nested_or_encoded_payloads(
    harness_module: ModuleType, surface: dict[str, object],
) -> None:
    with pytest.raises(AssertionError):
        harness_module.assert_private_surfaces(surface, (
            "E2E_SYNTHETIC_KEY_91f2", '"query":', '"price_minor":',
            '"arguments":', '"observation":',
        ))


def test_privacy_scanner_accepts_safe_metadata_and_visible_product_facts(
    harness_module: ModuleType,
) -> None:
    harness_module.assert_private_surfaces({
        "span_attributes": [{"tool_name": "search_products", "model_step": 1}],
        "logs": json.dumps({"event": "model_call_completed"}) + "\n",
        "visible_answer": "Demo headphones 299.00 CNY; historical 259.00 CNY.",
    }, ("E2E_SYNTHETIC_KEY_91f2", '"price_minor":'))


def test_invalid_docker_host_is_fixed_safe_ipc_before_container_creation(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-u", str(ROOT / "scripts" / "demo_e2e_harness.py"),
         "--static-dir", str(tmp_path)],
        input="", encoding="utf-8", capture_output=True, cwd=ROOT, timeout=15, check=False,
        env={**os.environ, "PYTHONIOENCODING": "utf-8",
             "DOCKER_HOST": "invalid-e2e-scheme://E2E_UNTRUSTED_DOCKER_SECRET"},
    )
    assert result.returncode == 1
    assert result.stderr == ""
    assert result.stdout == '{"ok": false, "error": "E2E real-stack harness failed."}\n'


@pytest.mark.parametrize(("command_text", "exit_code"), [
    ("", 0),  # EOF (including a disconnected parent) drains the owned lifespans.
    ('{"op":"E2E_UNTRUSTED_SECRET_COMMAND"}\n', 1),
    ('{"op":"stop","extra":"E2E_UNTRUSTED_SECRET_COMMAND"}\n', 1),
    ("E2E_UNTRUSTED_SECRET_COMMAND" * 200 + "\n", 1),
], ids=["eof", "unknown-command", "extra-field", "oversized"])
def test_private_ipc_eof_or_invalid_command_closes_apps_and_owned_container(
    command_text: str, exit_code: int, tmp_path: Path,
) -> None:
    # IPC lifecycle tests need no Node build. Browser E2E does not use this override.
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>Owned IPC lifecycle fixture</html>")
    # Fail instead of skipping if Docker is unavailable. Never stop unknown IDs.
    with closing(docker.from_env()) as client:
        owner_token = uuid4().hex
        with subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "scripts" / "demo_e2e_harness.py"),
             "--static-dir", str(tmp_path)],
            encoding="utf-8", stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, cwd=ROOT,
            env={**os.environ, "PYTHONIOENCODING": "utf-8",
                 "ECOMMERCE_E2E_OWNER_TOKEN": owner_token},
        ) as process:
            owner_filter = {"label": f"ecommerce-agent.e2e.owner-token={owner_token}"}
            try:
                deadline = time.monotonic() + 30
                while True:
                    owned = client.containers.list(all=True, filters=owner_filter)
                    if owned:
                        break
                    assert process.poll() is None, "Owned harness exited before container creation."
                    assert time.monotonic() < deadline, "Owned container was not observed in time."
                    time.sleep(0.05)
                # Prove a live, correctly attributed resource exists before asking it to exit.
                assert len(owned) == 1
                owned_id = owned[0].id
                assert owned[0].labels["ecommerce-agent.e2e.owner-token"] == owner_token
                stdout, stderr = process.communicate(input=command_text, timeout=90)
                assert process.returncode == exit_code
            finally:
                # A failed assertion must also release this subprocess's stdin/owned resources.
                if process.poll() is None:
                    try:
                        process.communicate(input="", timeout=30)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.communicate(timeout=10)
        assert "E2E_UNTRUSTED_SECRET_COMMAND" not in stdout + stderr
        assert "E2E_SYNTHETIC_DB_PASSWORD" not in stdout + stderr
        messages = [json.loads(line) for line in stdout.splitlines()]
        assert messages[0]["ok"] is True and "ready" in messages[0]
        assert messages[-1] == (
            {"ok": True, "stopped": True} if exit_code == 0
            else {"ok": False, "error": "E2E real-stack harness failed."}
        )
        # Other harnesses may start or stop concurrently; assert only this exact resource.
        assert client.containers.list(all=True, filters={"id": owned_id}) == []
        assert client.containers.list(all=True, filters=owner_filter) == []
