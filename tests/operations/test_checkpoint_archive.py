from pathlib import Path

import pytest

from ecommerce_agent.operations.checkpoints.archive import seal, unseal
from ecommerce_agent.operations.checkpoints.contracts import CheckpointError


def test_authenticated_roundtrip_never_overwrites_existing_paths(tmp_path: Path) -> None:
    source = tmp_path / "private.tar"
    source.write_bytes(b"PRIVATE_ORDER_AND_IMAGE" * 1000)
    bundle, restored = tmp_path / "checkpoint.ecbk", tmp_path / "restored.tar"
    seal(source, bundle, b"k" * 32, max_bytes=100000)
    assert b"PRIVATE_ORDER" not in bundle.read_bytes()
    unseal(bundle, restored, b"k" * 32, max_bytes=100000)
    assert restored.read_bytes() == source.read_bytes()
    with pytest.raises(CheckpointError):
        seal(source, bundle, b"k" * 32, max_bytes=100000)
    with pytest.raises(CheckpointError):
        unseal(bundle, restored, b"k" * 32, max_bytes=100000)


@pytest.mark.parametrize("mutation", ["key", "header", "body", "tag", "truncate", "budget"])
def test_bad_authentication_or_size_never_publishes_plaintext(
    tmp_path: Path, mutation: str
) -> None:
    source, bundle, output = (tmp_path / name for name in ("source", "bundle", "output"))
    source.write_bytes(b"PRIVATE" * 1000)
    seal(source, bundle, b"k" * 32, max_bytes=100000)
    value = bytearray(bundle.read_bytes())
    if mutation in {"header", "body", "tag"}:
        value[{"header": 1, "body": 40, "tag": -1}[mutation]] ^= 1
    elif mutation == "truncate":
        value = value[:-10]
    bundle.write_bytes(value)
    with pytest.raises(CheckpointError):
        unseal(
            bundle,
            output,
            b"x" * 32 if mutation == "key" else b"k" * 32,
            max_bytes=100 if mutation == "budget" else 100000,
        )
    assert not output.exists()


def test_failure_does_not_publish_partial_archive(tmp_path: Path) -> None:
    source, bundle = tmp_path / "source", tmp_path / "bundle"
    source.write_bytes(b"x" * 1000)
    with pytest.raises(CheckpointError):
        seal(source, bundle, b"k" * 32, max_bytes=100)
    assert not bundle.exists()
