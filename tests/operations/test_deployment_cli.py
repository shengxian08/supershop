from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from ecommerce_agent.operations.checkpoints import cli as checkpoint
from ecommerce_agent.operations.deployment import cli


def test_help_does_not_load_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "read_secret", lambda *a, **kw: pytest.fail("secret read"))
    with pytest.raises(SystemExit) as result:
        cli.parser().parse_args(["checkpoint", "--help"])
    assert result.value.code == 0


@pytest.mark.asyncio
async def test_status_reads_only_admin_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "commerce_admin_database").write_text("synthetic-database", encoding="utf-8")
    execute = AsyncMock(return_value={"state": "normal"})
    monkeypatch.setattr(checkpoint, "execute", execute)
    args = cli.parser().parse_args(["checkpoint", "status"])
    assert await cli.execute(args, root=tmp_path) == {"state": "normal"}
    assert execute.call_args.kwargs == {"database_url": "synthetic-database", "key": None}
