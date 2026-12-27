"""Audit every locked platform/version and reject incomplete or skipped reports."""

import argparse
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def identity(item: dict[str, Any]) -> tuple[str, str]:
    name, version = item.get("name"), item.get("version")
    if not isinstance(name, str) or not isinstance(version, str) or not name or not version:
        raise ValueError("Invalid dependency identity")
    return re.sub(r"[-_.]+", "-", name).lower(), version


def locked_inventory(root: Path) -> set[tuple[str, str]]:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((root / "uv.lock").read_text(encoding="utf-8"))
    expected = set()
    for package in lock["package"]:
        if package["source"] == {"editable": "."} and package["name"] == project["project"]["name"]:
            continue
        if package["source"] != {"registry": "https://pypi.org/simple"}:
            raise ValueError("Unsupported dependency source in advisory inventory")
        expected.add(identity(package))
    inventory = tomllib.loads((root / "requirements/pylock.toml").read_text(encoding="utf-8"))
    actual = {identity(package) for package in inventory["packages"]}
    if not expected or actual != expected:
        raise ValueError("Incomplete advisory inventory")
    return expected


def verify_report(report: dict[str, Any], expected: set[tuple[str, str]]) -> None:
    dependencies = report.get("dependencies")
    if not isinstance(dependencies, list):
        raise ValueError("Incomplete advisory report")
    if any(not isinstance(item, dict) or "skip_reason" in item for item in dependencies):
        raise ValueError("Incomplete advisory report")
    if {identity(item) for item in dependencies} != expected:
        raise ValueError("Incomplete advisory report")
    if any(not isinstance(item.get("vulns"), list) for item in dependencies):
        raise ValueError("Invalid advisory report")
    if any(item["vulns"] for item in dependencies):
        raise ValueError("Known dependency vulnerabilities found; review the report")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("python-audit.json"))
    args = parser.parse_args()
    try:
        expected = locked_inventory(ROOT)
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip_audit",
                "--strict",
                "--locked",
                str(ROOT / "requirements"),
                "--format",
                "json",
                "--output",
                str(args.output.resolve()),
            ],
            cwd=ROOT,
            check=False,
            timeout=600,
        )
        if result.returncode:
            raise ValueError("Advisory scanner did not pass")
        verify_report(json.loads(args.output.read_text(encoding="utf-8")), expected)
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        print(f"Dependency audit failed: {error}", file=sys.stderr)
        return 1
    print(f"Dependency audit passed: {len(expected)} locked package versions, all platforms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
