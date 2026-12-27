import importlib.util
import json
from pathlib import Path
from typing import Protocol, cast

import pytest


class OwnedEnvironment(Protocol):
    def verify(self, allow_missing: bool = False) -> None: ...


def environment(
    monkeypatch: pytest.MonkeyPatch, server: str
) -> tuple[OwnedEnvironment, list[tuple[str, ...]]]:
    path = Path(__file__).resolve().parents[3] / "scripts/kind_environment.py"
    spec = importlib.util.spec_from_file_location("kind_environment_guard", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls: list[tuple[str, ...]] = []

    def command(*args: str, **kwargs: object) -> str:
        calls.append(args)
        if args[0] == "config":
            return json.dumps(
                {
                    "contexts": [{"name": module.CONTEXT}],
                    "clusters": [{"name": module.CONTEXT, "cluster": {"server": server}}],
                }
            )
        return json.dumps({"metadata": {"labels": {"agent-deepening.owner": module.OWNER}}})

    instance = module.Environment(Path("public-owned-kubeconfig"), "kubectl")
    monkeypatch.setattr(instance, "command", command)
    return cast(OwnedEnvironment, instance), calls


@pytest.mark.parametrize(
    "server",
    [
        "https://production.example:6443",
        "http://127.0.0.1:6443",
        "https://127.0.0.1:6443/other",
        "https://user@127.0.0.1:6443",
    ],
)
def test_named_context_cannot_redirect_to_an_external_or_ambiguous_server(
    monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    instance, calls = environment(monkeypatch, server)
    with pytest.raises(ValueError, match="loopback"):
        instance.verify()
    assert len(calls) == 1


def test_owned_https_loopback_server_can_be_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    instance, calls = environment(monkeypatch, "https://127.0.0.1:61234")
    instance.verify()
    assert len(calls) == 2
