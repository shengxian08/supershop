import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_cli_offline_writes_sanitized_versioned_reports(tmp_path: Path) -> None:
    output = tmp_path / "smoke.json"
    run = subprocess.run([sys.executable, "scripts/evaluate_agent.py", "run",
                          "--output", str(output)],
                         cwd=ROOT, capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["total"] == report["passed"] == 9
    if report["git_revision"] is None:
        assert report["git_dirty"] is None
        assert report["git_metadata_available"] is False
    else:
        assert len(report["git_revision"]) == 40
        assert isinstance(report["git_dirty"], bool)
    assert len(report["source_sha256"]) == len(report["code_sha256"]) == 64
    assert output.with_suffix(".md").is_file()


def test_cli_offline_without_git_executable_retains_content_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    output = tmp_path / "no-git.json"
    run = subprocess.run(
        [sys.executable, "scripts/evaluate_agent.py", "run", "--output", str(output)],
        cwd=ROOT, capture_output=True, text=True, check=False, timeout=30,
    )
    assert run.returncode == 0, run.stderr
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["git_revision"] is report["git_dirty"] is None
    assert report["git_metadata_available"] is False
    assert len(report["source_sha256"]) == len(report["code_sha256"]) == 64
    assert len(report["dataset_sha256"]) == len(report["data_sha256"]) == 64
    assert report["passed"] == report["total"] == 9
    assert report["source_sha256"] in output.with_suffix(".md").read_text(encoding="utf-8")


def test_live_requires_explicit_opt_in_and_never_echoes_key(tmp_path: Path) -> None:
    env = {**os.environ, "ECOMMERCE_AGENT_OPENAI_API_KEY": "SECRET-MUST-NOT-APPEAR"}
    run = subprocess.run([sys.executable, "scripts/evaluate_agent.py", "run", "--mode", "live",
                          "--output", str(tmp_path / "live.json")],
                         cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert run.returncode == 2
    assert "live opt-in" in run.stderr
    assert "SECRET-MUST-NOT-APPEAR" not in run.stdout + run.stderr
    assert not (tmp_path / "live.json").exists()


def test_cli_comparison_exit_code_detects_regressions(tmp_path: Path) -> None:
    before = tmp_path / "before.json"
    after = tmp_path / "after.json"
    base = {"version": 1, "total": 1, "passed": 1, "dataset_sha256": "same",
            "pass_rate": 1.0, "cases": [{"id": "a", "passed": True}]}
    before.write_text(json.dumps(base), encoding="utf-8")
    after.write_text(json.dumps({**base, "pass_rate": 0.0, "passed": 0,
                                "cases": [{"id": "a", "passed": False}]}), encoding="utf-8")
    run = subprocess.run([sys.executable, "scripts/evaluate_agent.py", "compare", str(before),
                          str(after)], cwd=ROOT, capture_output=True, text=True, check=False)
    assert run.returncode == 1
    assert "regressed" in run.stdout
