"""Check monitoring rules with a pinned promtool, without a live server or receivers."""

import subprocess
from pathlib import Path

IMAGE = "prom/prometheus@sha256:63805ebb8d2b3920190daf1cb14a60871b16fd38bed42b857a3182bc621f4996"


def main() -> None:
    rules = Path(__file__).resolve().parents[1] / "ops" / "prometheus"
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--mount",
        f"type=bind,source={rules},target=/rules,readonly",
        "--workdir",
        "/rules",
        "--entrypoint",
        "/bin/promtool",
        IMAGE,
    ]
    for args in (
        ["check", "config", "prometheus.example.yml"],
        ["test", "rules", "commerce-worker-rules.test.yml"],
    ):
        subprocess.run([*command, *args], check=True, timeout=180)


if __name__ == "__main__":
    main()
