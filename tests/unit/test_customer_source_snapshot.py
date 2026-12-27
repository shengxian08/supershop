import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest


def snapshot_module() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts/customer_source_snapshot.py"
    assert path.is_file(), "Reproducible worktree snapshot implementation is missing"
    spec = importlib.util.spec_from_file_location("customer_source_snapshot", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def write(root: Path, path: str, content: str = "synthetic source") -> None:
    destination = root / path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")


def test_snapshot_includes_dirty_source_and_build_assets_without_secrets(tmp_path: Path) -> None:
    snapshot = snapshot_module()
    root = tmp_path / "repo"
    for path in (
        "src/app.py",
        "migrations/versions/new.py",
        "frontend/src/new.tsx",
        "frontend/public/assets/hero.png",
        "frontend/package-lock.json",
        "requirements/runtime.txt",
        "Dockerfile",
        "compose.portfolio-demo.yaml",
        "scripts/start.ps1",
        "eval/customer/a.jsonl",
    ):
        write(root, path)
    for path in (
        ".env",
        ".env.example",
        "src/.env.local",
        ".portfolio-demo/password.txt",
        ".git/config",
        ".venv/lib/cache.py",
        "frontend/node_modules/vendor.js",
        "frontend/dist/index.html",
        "src/__pycache__/app.pyc",
        "output/model.log",
        "ops/secrets/key.pem",
        "frontend/public/secret.key",
    ):
        write(root, path, "DO-NOT-PUBLISH")
    result = snapshot.create_snapshot(root, tmp_path / "artifact", require_git=False)
    manifest = json.loads((result / "manifest.json").read_text(encoding="utf-8"))
    included = {entry["path"] for entry in manifest["files"]}
    assert "frontend/public/assets/hero.png" in included
    assert "migrations/versions/new.py" in included
    assert "frontend/package-lock.json" in included
    assert not any(
        b"DO-NOT-PUBLISH" in f.read_bytes() for f in (result / "source").rglob("*") if f.is_file()
    )
    assert snapshot.verify_snapshot(result)["source_sha256"] == manifest["source_sha256"]


def test_content_hash_changes_for_untracked_source_and_rejects_tampering(tmp_path: Path) -> None:
    snapshot = snapshot_module()
    root = tmp_path / "repo"
    write(root, "src/new.py", "before")
    original = snapshot.build_manifest(root, require_git=False)
    write(root, "src/new.py", "after")
    changed = snapshot.build_manifest(root, require_git=False)
    assert original["code_sha256"] != changed["code_sha256"]
    artifact = snapshot.create_snapshot(root, tmp_path / "artifact", require_git=False)
    write(artifact / "source", "src/new.py", "tampered")
    with pytest.raises(ValueError, match="hash mismatch"):
        snapshot.verify_snapshot(artifact)


def test_snapshot_refuses_output_inside_repo_and_links_outside_repo(tmp_path: Path) -> None:
    snapshot = snapshot_module()
    root = tmp_path / "repo"
    write(root, "src/a.py")
    with pytest.raises(ValueError, match="outside"):
        snapshot.create_snapshot(root, root / "output", require_git=False)
    outside = tmp_path / "secret.txt"
    outside.write_text("DO-NOT-PUBLISH", encoding="utf-8")
    try:
        (root / "src/link.py").symlink_to(outside)
    except OSError:
        pytest.skip("This Windows account cannot create file symlinks")
    with pytest.raises(ValueError, match="link"):
        snapshot.build_manifest(root, require_git=False)


def test_snapshot_hash_covers_data_and_prompt_separately(tmp_path: Path) -> None:
    snapshot = snapshot_module()
    root = tmp_path / "repo"
    write(root, "src/ecommerce_agent/agent/runtime/context.py", "prompt-v1")
    write(root, "eval/customer-experience/acceptance.jsonl", "dataset-v1")
    original = snapshot.build_manifest(root, require_git=False)
    write(root, "eval/customer-experience/acceptance.jsonl", "dataset-v2")
    changed = snapshot.build_manifest(root, require_git=False)
    assert original["data_sha256"] != changed["data_sha256"]
    assert original["code_sha256"] == changed["code_sha256"]
    assert original["prompt_sha256"] == changed["prompt_sha256"]
    write(root, "src/ecommerce_agent/agent/runtime/context.py", "prompt-v2")
    assert (
        changed["prompt_sha256"]
        != snapshot.build_manifest(root, require_git=False)["prompt_sha256"]
    )


def test_snapshot_verification_ignores_runtime_state_and_import_caches(tmp_path: Path) -> None:
    snapshot = snapshot_module()
    root = tmp_path / "repo"
    write(root, "src/app.py")
    artifact = snapshot.create_snapshot(root, tmp_path / "artifact", require_git=False)
    write(artifact / "source", ".portfolio-demo/runtime.env", "SECRET-NOT-SOURCE")
    write(artifact / "source", "scripts/__pycache__/app.pyc", "cache")
    assert snapshot.verify_snapshot(artifact)["source_sha256"]
    write(artifact / "source", "src/unexpected.py", "new application code")
    with pytest.raises(ValueError, match="file list"):
        snapshot.verify_snapshot(artifact)
