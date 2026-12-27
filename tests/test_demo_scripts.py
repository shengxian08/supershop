import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")
SHELLS = [shell for name in ("pwsh", "powershell") if (shell := shutil.which(name))]
pytestmark = pytest.mark.skipif(
    POWERSHELL is None, reason="PowerShell is required for lifecycle script tests"
)


def _quote(value: Path | str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("native_exit", [0, 7])
def test_native_progress_on_stderr_does_not_hide_the_actual_exit_code(
    tmp_path: Path,
    shell: str,
    native_exit: int,
) -> None:
    import sys

    program = (
        "import sys; print('native-success'); "
        f"print('native-progress', file=sys.stderr); sys.exit({native_exit})"
    )
    wrapper = tmp_path / "native-progress.ps1"
    wrapper.write_text(
        f". {_quote(ROOT / 'scripts/demo_common.ps1')}\n"
        f"function global:docker {{ & {_quote(sys.executable)} -c {_quote(program)} }}\n"
        "try {\n"
        "  $result = Invoke-DemoDocker -Arguments @('compose', 'down')\n"
        "  if ($result -ne 'native-success') { throw 'Unexpected output' }\n"
        "  Write-Output 'accepted'; exit 0\n"
        "} catch { Write-Output 'rejected'; exit 9 }\n",
        encoding="utf-8-sig",
    )
    result = subprocess.run(
        [shell, "-NoProfile", "-File", str(wrapper)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    assert result.returncode == (0 if native_exit == 0 else 9)
    assert result.stdout.strip() == ("accepted" if native_exit == 0 else "rejected")
    assert result.stderr == ""


@pytest.mark.parametrize("kind", ["volume", "network"])
def test_unlabelled_exact_named_resource_is_rejected_before_compose_reuse(
    tmp_path: Path,
    kind: str,
) -> None:
    wrapper = tmp_path / "collision.ps1"
    suffix = "_demo_postgres_data" if kind == "volume" else "_demo"
    wrapper.write_text(
        f". {_quote(ROOT / 'scripts/demo_common.ps1')}\n"
        "$global:DemoCollisionContext = Get-DemoContext\n"
        f"$global:DemoCollisionKind = '{kind}'\n"
        f"$global:DemoCollisionName = $global:DemoCollisionContext.Project + '{suffix}'\n"
        """function global:docker {
    $global:LASTEXITCODE = 0
    $items = @($args)
    if ($items[0] -eq $global:DemoCollisionKind -and $items[1] -eq 'ls' -and
        $items -contains "name=$global:DemoCollisionName") { return $global:DemoCollisionName }
    if ($items[0] -eq $global:DemoCollisionKind -and $items[1] -eq 'inspect') { return '{}' }
}
try { Assert-DemoOwnership -Context $global:DemoCollisionContext; exit 0 }
catch { Write-Output 'ownership refused'; exit 9 }
""",
        encoding="utf-8-sig",
    )
    assert POWERSHELL is not None
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-File", str(wrapper)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    assert result.returncode == 9
    assert result.stdout.strip() == "ownership refused"
    assert result.stderr == ""


@pytest.mark.parametrize("delete_data", [False, True])
@pytest.mark.parametrize("owned", [False, True])
def test_stop_checks_ownership_and_only_explicitly_deletes_the_demo_volume(
    tmp_path: Path,
    delete_data: bool,
    owned: bool,
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ["demo_common.ps1", "stop_demo.ps1"]:
        shutil.copyfile(ROOT / "scripts" / name, scripts / name)
    state = tmp_path / ".demo"
    state.mkdir()
    (state / "runtime.env").write_text("POSTGRES_PASSWORD=" + "a" * 64, encoding="ascii")
    calls = tmp_path / "calls.jsonl"
    wrapper = tmp_path / "invoke.ps1"
    wrapper.write_text(
        f". {_quote(scripts / 'demo_common.ps1')}\n"
        "$global:DemoTestContext = Get-DemoContext\n"
        f"$global:DemoTestCalls = {_quote(calls)}\n"
        f"$global:DemoTestPurpose = '{'interactive-demo' if owned else 'unknown-project'}'\n"
        """function global:docker {
    $items = @($args)
    $global:LASTEXITCODE = 0
    ConvertTo-Json -InputObject $items -Compress | Add-Content -LiteralPath $global:DemoTestCalls
    $labels = @{
        'com.docker.compose.project' = $global:DemoTestContext.Project
        'com.ecommerce-agent.workspace' = $global:DemoTestContext.Identity
        'com.ecommerce-agent.purpose' = $global:DemoTestPurpose
        'com.docker.compose.service' = 'app-demo'
        'com.docker.compose.network' = 'demo'
        'com.docker.compose.volume' = 'demo_postgres_data'
    }
    if ($items[0] -eq 'ps') { return 'test-container' }
    if ($items[0] -eq 'inspect') { return ($labels | ConvertTo-Json -Compress) }
    if ($items[0] -eq 'network' -and $items[1] -eq 'ls') { return 'test-network' }
    if ($items[0] -eq 'volume' -and $items[1] -eq 'ls') {
        return "$($global:DemoTestContext.Project)_demo_postgres_data"
    }
    if ($items[1] -eq 'inspect') { return ($labels | ConvertTo-Json -Compress) }
}
"""
        f"& {_quote(scripts / 'stop_demo.ps1')} {'-DeleteData' if delete_data else ''}\n"
        "exit $LASTEXITCODE\n",
        encoding="utf-8",
    )
    assert POWERSHELL is not None
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-File", str(wrapper)],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        text=True,
        timeout=20,
    )
    commands = [json.loads(line) for line in calls.read_text(encoding="utf-8-sig").splitlines()]
    destructive = [cmd for cmd in commands if "down" in cmd or cmd[:2] == ["volume", "rm"]]
    if not owned:
        assert result.returncode != 0
        assert destructive == []
    else:
        assert result.returncode == 0, result.stderr
        assert sum("down" in cmd for cmd in commands) == 1
        removals = [cmd for cmd in commands if cmd[:2] == ["volume", "rm"]]
        assert len(removals) == int(delete_data)
        if removals:
            assert len(removals[0]) == 3
            assert removals[0][2].startswith("ecommerce-agent-demo-")
            assert removals[0][2].endswith("_demo_postgres_data")
    assert all(
        "prune" not in cmd and "--volumes" not in cmd and "--remove-orphans" not in cmd
        for cmd in commands
    )
    assert "a" * 64 not in result.stdout + result.stderr + calls.read_text(encoding="utf-8-sig")


@pytest.mark.parametrize("name", ["APP_ENV", "ECOMMERCE_AGENT_ENVIRONMENT"])
def test_start_refuses_production_before_docker_or_state_creation(
    tmp_path: Path, name: str
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for source in ["demo_common.ps1", "start_demo.ps1"]:
        shutil.copyfile(ROOT / "scripts" / source, scripts / source)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("ECOMMERCE_")
    }
    environment[name] = " production "
    assert POWERSHELL is not None
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-File", str(scripts / "start_demo.ps1")],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert not (tmp_path / ".demo").exists()


def test_start_openai_without_server_key_fails_before_creating_state(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for source in ["demo_common.ps1", "start_demo.ps1"]:
        shutil.copyfile(ROOT / "scripts" / source, scripts / source)
    environment = {
        key: value for key, value in os.environ.items() if not key.startswith("ECOMMERCE_")
    }
    environment.pop("APP_ENV", None)
    assert POWERSHELL is not None
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-File", str(scripts / "start_demo.ps1"), "-Provider", "openai"],
        env=environment,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert not (tmp_path / ".demo").exists()


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize("failure_stage", [None, "build", "up"])
def test_portfolio_start_updates_the_complete_image_pipeline(
    tmp_path: Path, shell: str, failure_stage: str | None
) -> None:
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ["portfolio_demo_common.ps1", "start_portfolio_demo.ps1"]:
        shutil.copyfile(ROOT / "scripts" / name, scripts / name)
    state = tmp_path / ".portfolio-demo"
    state.mkdir()
    credentials = (
        f"PORTFOLIO_POSTGRES_PASSWORD={'a' * 64}\n"
        f"PORTFOLIO_DEMO_SESSION_KEY={'b' * 64}\n"
        "PORTFOLIO_DEMO_WORKSPACE_ID=test-workspace\n"
        "PORTFOLIO_DEMO_PORT=8002\n"
    )
    env_file = state / "runtime.env"
    env_file.write_text(credentials, encoding="ascii")
    calls = tmp_path / "calls.jsonl"
    wrapper = tmp_path / "invoke.ps1"
    wrapper.write_text(
        f". {_quote(scripts / 'portfolio_demo_common.ps1')}\n"
        "$global:PortfolioTestContext = Get-PortfolioDemoContext\n"
        f"$global:PortfolioTestCalls = {_quote(calls)}\n"
        f"$global:PortfolioTestFailure = {_quote(failure_stage or '')}\n"
        """function global:docker {
    $items = @($args)
    $global:LASTEXITCODE = 0
    ConvertTo-Json -InputObject $items -Compress |
        Add-Content -LiteralPath $global:PortfolioTestCalls
    if ($items[0] -eq 'ps') { return 'existing-migration-container' }
    if ($items[0] -eq 'inspect') {
        return (@{
            'com.docker.compose.project' = $global:PortfolioTestContext.Project
            'com.ecommerce-agent.workspace' = $global:PortfolioTestContext.Identity
            'com.ecommerce-agent.purpose' = 'portfolio-demo'
            'com.docker.compose.service' = 'portfolio-migrate'
        } | ConvertTo-Json -Compress)
    }
    if (($items[0] -eq 'build' -and $global:PortfolioTestFailure -eq 'build') -or
        ($items[0] -eq 'compose' -and $items -contains 'up' -and
         $global:PortfolioTestFailure -eq 'up')) { $global:LASTEXITCODE = 17 }
}
function global:Invoke-WebRequest {
    param($Uri, [switch]$UseBasicParsing, [int]$TimeoutSec)
    return [pscustomobject]@{ StatusCode = 200 }
}
"""
        f"& {_quote(scripts / 'start_portfolio_demo.ps1')}\n"
        "exit $LASTEXITCODE\n",
        encoding="utf-8-sig",
    )
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ECOMMERCE_", "PORTFOLIO_", "APP_ENV"))
    }
    result = subprocess.run(
        [shell, "-NoProfile", "-File", str(wrapper)],
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    commands = [json.loads(line) for line in calls.read_text(encoding="utf-8-sig").splitlines()]
    builds = [cmd for cmd in commands if cmd[0] == "build"]
    updates = [cmd for cmd in commands if cmd[0] == "compose" and "up" in cmd]
    assert len(builds) == 1
    assert builds[0][builds[0].index("-t") + 1] == "enterprise-ecommerce-agent:portfolio-demo"
    if failure_stage == "build":
        assert updates == []
    else:
        assert len(updates) == 1
        update = updates[0]
        assert commands.index(builds[0]) < commands.index(update)
        assert {arg for arg in update if arg.startswith("portfolio-")} == {
            "portfolio-migrate",
            "portfolio-seed",
            "portfolio-app",
        }
        assert "--force-recreate" in update
        assert "--no-build" in update
        assert "--no-deps" not in update
    if failure_stage is None:
        assert result.returncode == 0, result.stderr
        assert "Portfolio Demo ready:" in result.stdout
    else:
        assert result.returncode != 0
        assert "Portfolio Demo ready:" not in result.stdout
    assert env_file.read_text(encoding="ascii") == credentials
    assert all(
        not {"down", "prune", "--volumes", "--renew-anon-volumes"}.intersection(cmd)
        for cmd in commands
    )
