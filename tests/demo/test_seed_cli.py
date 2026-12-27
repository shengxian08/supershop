import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ERROR = "Demo seed failed; check the explicit demo tenant and configuration."


@pytest.mark.parametrize(
    "arguments,extra",
    [
        ([], {}),
        (["--tenant-id", "private-invalid-tenant"], {}),
        (["--tenant-id", "00000000-0000-4000-8000-000000000001"], {}),
        (["--tenant-id", "d1000000-0000-4000-8000-000000000001"], {"APP_ENV": "production"}),
        (
            ["--tenant-id", "d1000000-0000-4000-8000-000000000001"],
            {"ECOMMERCE_AGENT_ENVIRONMENT": "production"},
        ),
        (
            ["--tenant-id", "d1000000-0000-4000-8000-000000000001"],
            {"ECOMMERCE_AGENT_DATABASE_URL": "private-invalid-url"},
        ),
        (
            ["--tenant-id", "d1000000-0000-4000-8000-000000000001"],
            {
                "ECOMMERCE_AGENT_DATABASE_URL": "postgresql+asyncpg://private:secret@127.0.0.1:1/private"
            },
        ),
        (
            ["--tenant-id", "d1000000-0000-4000-8000-000000000001"],
            {"ECOMMERCE_AGENT_DATABASE_POOL_SIZE": "private-invalid-value"},
        ),
    ],
)
def test_cli_requires_explicit_allowlisted_tenant_and_hides_all_failures(
    arguments: list[str],
    extra: dict[str, str],
    tmp_path: Path,
) -> None:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("ECOMMERCE_AGENT_") and key != "APP_ENV"
    }
    env.update(extra)
    completed = subprocess.run(
        [sys.executable, str(ROOT / "scripts/seed_demo_data.py"), *arguments],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=10,
    )
    assert completed.returncode == 1
    assert completed.stdout == "" and completed.stderr.strip() == ERROR
