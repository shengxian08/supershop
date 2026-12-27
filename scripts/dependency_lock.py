"""Export/check the reviewed uv lock or install hashed wheels into the current Python."""

import argparse
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROFILES = {
    "runtime": ["--extra", "server"],
    "dev": ["--extra", "server", "--extra", "dev"],
    "build": ["--only-group", "build"],
    "tooling": ["--only-group", "tooling"],
    "inventory": ["--all-extras", "--all-groups"],
}


def environment() -> dict[str, str]:
    result = {
        key: value for key, value in os.environ.items() if not key.startswith(("UV_", "PIP_"))
    }
    result["PIP_CONFIG_FILE"] = os.devnull
    return result


def export_requirements(root: Path, uv: str, *, write: bool) -> None:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    pinned = next(
        value[4:] for value in project["dependency-groups"]["tooling"] if value.startswith("uv==")
    )
    version = subprocess.run(
        [uv, "--version"], check=True, capture_output=True, text=True, env=environment(), timeout=30
    ).stdout.strip()
    if version.split()[:2] != ["uv", pinned]:
        raise ValueError("Use the pinned uv version from requirements/tooling.txt")
    rendered = {}
    for profile, flags in PROFILES.items():
        result = subprocess.run(
            [
                uv,
                "export",
                "--locked",
                "--offline",
                "--no-config",
                "--no-default-groups",
                "--no-emit-project",
                "--no-header",
                "--no-annotate",
                "--format",
                "pylock.toml" if profile == "inventory" else "requirements.txt",
                *flags,
            ],
            cwd=root,
            env=environment(),
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=120,
        )
        rendered[profile] = result.stdout.replace("\r\n", "\n")
    for profile, content in rendered.items():
        target = (
            root / "requirements" / ("pylock.toml" if profile == "inventory" else profile + ".txt")
        )
        if write:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8", newline="\n")
        elif not target.is_file() or target.read_text(encoding="utf-8") != content:
            raise ValueError("Stale dependency export: " + profile)


def install(root: Path, profile: str) -> None:
    if profile not in {"runtime", "dev", "tooling"}:
        raise ValueError("Invalid installation profile")
    files = [profile] if profile == "tooling" else ["build", profile]
    for name in files:
        if not (root / "requirements" / (name + ".txt")).is_file():
            raise ValueError("Missing dependency export: " + name)
    pip = [sys.executable, "-m", "pip", "--isolated"]
    subprocess.run(
        [
            *pip,
            "install",
            "--index-url",
            "https://pypi.org/simple",
            "--require-hashes",
            "--only-binary=:all:",
            *[
                arg
                for name in files
                for arg in ("-r", str(root / "requirements" / (name + ".txt")))
            ],
        ],
        cwd=root,
        env=environment(),
        check=True,
        timeout=600,
    )
    if profile != "tooling":
        subprocess.run(
            [
                *pip,
                "install",
                "--no-index",
                "--no-deps",
                "--no-build-isolation",
                *(["--editable"] if profile == "dev" else []),
                str(root),
            ],
            cwd=root,
            env=environment(),
            check=True,
            timeout=120,
        )
    subprocess.run([*pip, "check"], cwd=root, env=environment(), check=True, timeout=60)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "export", "install"))
    parser.add_argument("--uv", default="uv")
    parser.add_argument("--profile", choices=("runtime", "dev", "tooling"), default="dev")
    args = parser.parse_args()
    try:
        if args.action == "install":
            install(ROOT, args.profile)
        else:
            export_requirements(ROOT, args.uv, write=args.action == "export")
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f"Dependency {args.action} failed: {error}", file=sys.stderr)
        return 1
    print("Dependency " + args.action + " passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
