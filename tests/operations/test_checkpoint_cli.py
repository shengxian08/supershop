import base64
import json
import sys
from pathlib import Path

import pytest

from ecommerce_agent.operations.checkpoints.archive import seal
from ecommerce_agent.operations.checkpoints.cli import main
from ecommerce_agent.operations.checkpoints.package import pack
from tests.operations.test_checkpoint_package import manifest


def test_verify_needs_no_database_and_does_not_print_key_or_business_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("ECOMMERCE_AGENT_DATABASE_URL", raising=False)
    key = base64.b64encode(b"k" * 32).decode()
    monkeypatch.setenv("ECOMMERCE_CHECKPOINT_KEY", key)
    source = tmp_path / "source"
    source.mkdir()
    (source / "database.dump").write_bytes(b"DATABASE")
    pack(source, manifest(), tmp_path / "plain.tar")
    seal(tmp_path / "plain.tar", tmp_path / "backup.ecbk", b"k" * 32)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "checkpoint",
            "verify",
            "--input",
            str(tmp_path / "backup.ecbk"),
            "--workdir",
            str(tmp_path),
        ],
    )
    main()
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["verified"] is True and result["files"] == 1
    assert key not in output.out and "DATABASE" not in output.out and not output.err
    assert not list(tmp_path.glob(".verify-*"))


@pytest.mark.parametrize("key", ["INVALID-KEY-SENTINEL", base64.b64encode(b"short").decode()])
def test_key_errors_are_finite_and_hide_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    key: str,
) -> None:
    monkeypatch.setenv("ECOMMERCE_CHECKPOINT_KEY", key)
    monkeypatch.setattr(
        sys,
        "argv",
        ["checkpoint", "verify", "--input", str(tmp_path / "absent"), "--workdir", str(tmp_path)],
    )
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {"error": "CHECKPOINT_KEY_REQUIRED"}
    assert key not in output.out and not output.err
