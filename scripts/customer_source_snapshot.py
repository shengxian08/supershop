"""Hash and copy the current application worktree, without credentials or runtime data.

This copies file bytes from disk, including untracked source. It never checks out,
resets, commits, starts services, or reads an environment file.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

SOURCE_DIRECTORIES = (
    "src",
    "frontend",
    "migrations",
    "requirements",
    "scripts",
    "ops",
    "tests",
    "eval",
    "evals",
    ".github",
)
ROOT_FILES = {
    "Dockerfile",
    "pyproject.toml",
    "uv.lock",
    "alembic.ini",
    "README.md",
    ".dockerignore",
    ".gitignore",
    "package.json",
    "package-lock.json",
    "requirements.txt",
}
EXCLUDED_PARTS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".portfolio-demo",
    ".demo",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    ".worktrees",
    "build",
    "dist",
    "output",
    "tmp",
    "artifacts",
    "artifact",
    "logs",
    "log",
    "coverage",
    "test-results",
    "playwright-report",
    "blob-report",
    "secrets",
    ".secrets",
}
EXCLUDED_SUFFIXES = {
    ".pyc",
    ".pyo",
    ".log",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".dump",
    ".bak",
}


def excluded(relative: Path) -> bool:
    parts = [part.lower() for part in relative.parts]
    return (
        any(part in EXCLUDED_PARTS or part.startswith(".env") for part in parts)
        or relative.suffix.lower() in EXCLUDED_SUFFIXES
        or relative.name.lower() in {"credentials.json", "credentials", "id_rsa", "id_ed25519"}
    )


def source_files(root: Path) -> list[Path]:
    root = root.resolve(strict=True)
    found: list[Path] = []
    for directory in SOURCE_DIRECTORIES:
        base = root / directory
        if not base.exists():
            continue
        if base.is_symlink() or base.is_junction():
            raise ValueError("Source directory link is not allowed")
        for parent, directories, files in os.walk(base, followlinks=False):
            parent_path = Path(parent)
            allowed_directories = []
            for name in sorted(directories):
                path = parent_path / name
                if excluded(path.relative_to(root)):
                    continue
                if path.is_symlink() or path.is_junction():
                    raise ValueError("Source directory link is not allowed")
                allowed_directories.append(name)
            directories[:] = allowed_directories
            for name in sorted(files):
                path = parent_path / name
                relative = path.relative_to(root)
                if excluded(relative):
                    continue
                if path.is_symlink() or path.is_junction():
                    raise ValueError("Source file link is not allowed")
                if not path.resolve(strict=True).is_relative_to(root):
                    raise ValueError("Source file escapes root")
                found.append(path)
    for path in root.iterdir():
        if path.name in ROOT_FILES or (
            path.name.startswith("compose") and path.suffix in {".yaml", ".yml"}
        ):
            if path.is_symlink() or path.is_junction():
                raise ValueError("Source file link is not allowed")
            if path.is_file() and not excluded(path.relative_to(root)):
                found.append(path)
    return sorted(found, key=lambda path: path.relative_to(root).as_posix())


def entries_hash(entries: list[dict[str, Any]]) -> str:
    # Paths and sizes are part of identity, so renames cannot preserve the version.
    ordered = sorted(entries, key=lambda entry: entry["path"])
    return sha256(
        json.dumps(ordered, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


def content_hashes(entries: list[dict[str, Any]]) -> dict[str, str]:
    data = [entry for entry in entries if entry["path"].startswith(("eval/", "evals/"))]
    code = [entry for entry in entries if entry not in data]
    prompts = [
        entry
        for entry in code
        if entry["path"].startswith(
            (
                "src/ecommerce_agent/agent/runtime/",
                "src/ecommerce_agent/tools/",
            )
        )
        or entry["path"] == "src/ecommerce_agent/portfolio/app.py"
    ]
    return {
        "source_sha256": entries_hash(entries),
        "code_sha256": entries_hash(code),
        "data_sha256": entries_hash(data),
        "prompt_sha256": entries_hash(prompts),
    }


def git_metadata(root: Path, *, require_git: bool) -> dict[str, Any]:
    def git(*arguments: str) -> str:
        result = subprocess.run(
            ["git", "-C", str(root), *arguments],
            check=True,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )
        return result.stdout.rstrip("\r\n")

    try:
        if Path(git("rev-parse", "--show-toplevel")).resolve() != root.resolve():
            raise ValueError("Source root must be the Git worktree root")
        revision = git("rev-parse", "HEAD")
        status = git(
            "-c", "core.quotepath=false", "status", "--porcelain=v1", "--untracked-files=all"
        )
        return {
            "revision": revision,
            "branch": git("branch", "--show-current"),
            "dirty": bool(status),
            "dirty_status": status.splitlines(),
        }
    except (OSError, subprocess.SubprocessError):
        if require_git:
            raise ValueError("Git revision is required for this snapshot") from None
        return {
            "revision": None,
            "branch": None,
            "dirty": None,
            "dirty_status": [],
            "note": "No Git metadata; use the verified original snapshot manifest",
        }


def build_manifest(root: Path, *, require_git: bool = True) -> dict[str, Any]:
    root = root.resolve(strict=True)
    entries = []
    for path in source_files(root):
        data = path.read_bytes()
        entries.append(
            {
                "path": path.relative_to(root).as_posix(),
                "size": len(data),
                "sha256": sha256(data).hexdigest(),
            }
        )
    return {
        "schema_version": 1,
        "created_at": datetime.now(UTC).isoformat(),
        "git": git_metadata(root, require_git=require_git),
        "files": entries,
        **content_hashes(entries),
        "prompt_hash_scope": "Exact runtime, tool-contract and Portfolio composition source bytes",
        "selection": {
            "directories": list(SOURCE_DIRECTORIES),
            "root_files": sorted(ROOT_FILES),
            "excluded_parts": sorted(EXCLUDED_PARTS),
            "environment_files": "all .env*",
            "excluded_suffixes": sorted(EXCLUDED_SUFFIXES),
        },
    }


def ensure_external_output(root: Path, destination: Path) -> Path:
    root = root.resolve(strict=True)
    destination = destination.resolve()
    if destination == root or destination.is_relative_to(root):
        raise ValueError("Artifact output must be outside the source root")
    return destination


def create_snapshot(root: Path, output: Path, *, require_git: bool = True) -> Path:
    root = root.resolve(strict=True)
    output = ensure_external_output(root, output)
    manifest = build_manifest(root, require_git=require_git)
    output.mkdir(parents=True, exist_ok=False)
    source = output / "source"
    source.mkdir()
    for entry in manifest["files"]:
        data = (root / entry["path"]).read_bytes()
        if sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("Source changed during snapshot: hash mismatch")
        destination = source / entry["path"]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    (output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    verify_snapshot(output)
    current = build_manifest(root, require_git=require_git)
    if current["source_sha256"] != manifest["source_sha256"]:
        raise ValueError("Source changed during snapshot: hash mismatch")
    return output


def verify_snapshot(output: Path) -> dict[str, Any]:
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("schema_version") != 1:
        raise ValueError("Unsupported snapshot version")
    source = (output / "source").resolve(strict=True)
    for entry in manifest["files"]:
        relative = Path(entry["path"])
        path = source / relative
        if relative.is_absolute() or ".." in relative.parts or excluded(relative):
            raise ValueError("Unsafe snapshot manifest path")
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(source):
            raise ValueError("Unsafe snapshot file link")
        data = path.read_bytes()
        if len(data) != entry["size"] or sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError("Snapshot hash mismatch")
    actual = {
        path.relative_to(source).as_posix()
        for path in source.rglob("*")
        if path.is_file() and not excluded(path.relative_to(source))
    }
    expected = {entry["path"] for entry in manifest["files"]}
    if actual != expected or len(expected) != len(manifest["files"]):
        raise ValueError("Snapshot file list hash mismatch")
    for key, value in content_hashes(manifest["files"]).items():
        if manifest.get(key) != value:
            raise ValueError("Snapshot content version hash mismatch")
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument(
        "--verify", type=Path, help="Existing snapshot directory; performs no writes"
    )
    parser.add_argument("--manifest-only", action="store_true")
    parser.add_argument("--allow-no-git", action="store_true")
    args = parser.parse_args()
    if args.verify:
        manifest = verify_snapshot(args.verify)
    elif args.output_dir:
        if args.manifest_only:
            output = ensure_external_output(args.source_root, args.output_dir)
            output.mkdir(parents=True, exist_ok=False)
            manifest = build_manifest(args.source_root, require_git=not args.allow_no_git)
            (output / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        else:
            manifest = verify_snapshot(create_snapshot(
                args.source_root, args.output_dir, require_git=not args.allow_no_git,
            ))
    else:
        parser.error("--output-dir or --verify is required")
    print(
        json.dumps(
            {
                "source_sha256": manifest["source_sha256"],
                "files": len(manifest["files"]),
                "git_revision": manifest["git"]["revision"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
