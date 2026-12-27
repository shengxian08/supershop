import asyncio
import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest


def test_frozen_tasks_and_strategy_jobs_are_independent_and_complete(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            str(root / "scripts/agent_evaluation.py"),
            "--export-jobs",
            str(tmp_path / "jobs.jsonl"),
        ],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    jobs = [json.loads(line) for line in (tmp_path / "jobs.jsonl").read_text().splitlines()]
    assert len(jobs) == 120 * 3 * 4
    assert {j["repeat"] for j in jobs} == {1, 2, 3}
    assert len({j["case"]["id"] for j in jobs}) == 120
    assert len({j["case"]["prompt"] for j in jobs}) == 120
    assert all(j["metadata"]["dataset_sha256"] and j["metadata"]["code_sha256"] for j in jobs)
    assert {j["case"]["task_mode"] for j in jobs} == {"shopping", "merchant_ops", "aftersales"}


def test_export_jobs_without_git_executable_retains_content_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PATH", str(tmp_path))
    output = tmp_path / "jobs.jsonl"
    result = subprocess.run(
        [sys.executable, str(root / "scripts/agent_evaluation.py"), "--export-jobs", str(output)],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr
    jobs = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert len(jobs) == 120 * 3 * 4
    metadata = jobs[0]["metadata"]
    assert metadata["code_commit"] is metadata["working_tree_dirty"] is None
    assert metadata["git_metadata_available"] is False
    assert len(metadata["source_sha256"]) == len(metadata["code_sha256"]) == 64
    assert len(metadata["dataset_sha256"]) == len(metadata["data_sha256"]) == 64
    assert all(job["metadata"] == metadata for job in jobs)


@pytest.mark.parametrize("script", ["evaluate_agent.py", "agent_evaluation.py"])
def test_evaluation_preserves_available_git_provenance(
    monkeypatch: pytest.MonkeyPatch, script: str,
) -> None:
    root = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(root / "scripts"))
    namespace = runpy.run_path(str(root / "scripts" / script))
    # A synthetic snapshot-adapter result checks that neither CLI masks a real revision.
    revision = "1" * 40

    def git_metadata(root: Path, *, require_git: bool) -> dict[str, object]:
        return {"revision": revision, "dirty": True, "branch": "test", "dirty_status": []}

    monkeypatch.setattr(sys.modules["customer_source_snapshot"], "git_metadata", git_metadata)
    if script == "evaluate_agent.py":
        args = namespace["parser"]().parse_args(["run"])
        metadata = asyncio.run(namespace["run_evaluation"](args))
        assert metadata["git_revision"] == revision
        assert metadata["git_dirty"] is True
    else:
        freeze, _ = namespace["load"]()
        metadata = namespace["metadata"](freeze)
        assert metadata["code_commit"] == revision
        assert metadata["working_tree_dirty"] is True
    assert metadata["git_metadata_available"] is True
    assert len(metadata["source_sha256"]) == len(metadata["code_sha256"]) == 64
