"""The lock gate must reject drift without silently rewriting reviewed files."""

import runpy
import subprocess
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/dependency_lock.py"


def test_check_detects_stale_export_and_write_is_explicit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = runpy.run_path(str(SCRIPT))
    (tmp_path / "requirements").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[dependency-groups]\ntooling = ["uv==0.13.4"]\n', encoding="utf-8"
    )
    for profile in ("runtime", "dev", "build", "tooling"):
        (tmp_path / f"requirements/{profile}.txt").write_text("old\n", encoding="utf-8")

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(
                command, 0, "uv 0.13.4 (commit date platform)\n", ""
            )
        return subprocess.CompletedProcess(command, 0, "new==1 --hash=sha256:abc\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="Stale dependency export"):
        module["export_requirements"](tmp_path, "uv", write=False)
    assert (tmp_path / "requirements/runtime.txt").read_text(encoding="utf-8") == "old\n"
    module["export_requirements"](tmp_path, "uv", write=True)
    module["export_requirements"](tmp_path, "uv", write=False)


def test_export_failure_does_not_publish_partial_updates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = runpy.run_path(str(SCRIPT))
    (tmp_path / "requirements").mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[dependency-groups]\ntooling = ["uv==0.13.4"]\n', encoding="utf-8"
    )
    original = tmp_path / "requirements/runtime.txt"
    original.write_text("reviewed\n", encoding="utf-8")

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, "uv 0.13.4\n", "")
        if "dev" in command:
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, "new\n", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        module["export_requirements"](tmp_path, "uv", write=True)
    assert original.read_text(encoding="utf-8") == "reviewed\n"


def test_advisory_inventory_includes_other_platforms_and_rejects_omissions(tmp_path: Path) -> None:
    module = runpy.run_path(str(SCRIPT.with_name("audit_dependencies.py")))
    (tmp_path / "requirements").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname="app"\n', encoding="utf-8")
    (tmp_path / "uv.lock").write_text(
        '[[package]]\nname="app"\nversion="1"\nsource={editable="."}\n'
        '[[package]]\nname="pywin32"\nversion="312"\n'
        'source={registry="https://pypi.org/simple"}\n',
        encoding="utf-8",
    )
    inventory = tmp_path / "requirements/pylock.toml"
    inventory.write_text("packages=[]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Incomplete advisory inventory"):
        module["locked_inventory"](tmp_path)
    inventory.write_text(
        '[[packages]]\nname="pywin32"\nversion="312"\nmarker="sys_platform == \'win32\'"\n',
        encoding="utf-8",
    )
    expected = module["locked_inventory"](tmp_path)
    assert expected == {("pywin32", "312")}
    with pytest.raises(ValueError, match="Incomplete advisory report"):
        module["verify_report"]({"dependencies": []}, expected)
    with pytest.raises(ValueError, match="Incomplete advisory report"):
        module["verify_report"](
            {"dependencies": [{"name": "pywin32", "skip_reason": "platform"}]}, expected
        )
    module["verify_report"](
        {"dependencies": [{"name": "pywin32", "version": "312", "vulns": []}]}, expected
    )
