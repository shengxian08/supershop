import json
from pathlib import Path


def test_kind_manifest_separates_roles_and_limits_public_surface() -> None:
    root = Path(__file__).resolve().parents[3]
    manifest = json.loads((root / "ops/kind/workloads.json").read_text())
    items = {(item["kind"], item["metadata"]["name"]): item for item in manifest["items"]}
    for name, role in [
        ("api", "api"),
        ("agent-worker", "agent-worker"),
        ("business-worker", "business-worker"),
    ]:
        pod = items["Deployment", name]["spec"]["template"]["spec"]
        assert pod["terminationGracePeriodSeconds"] >= 20
        container = pod["containers"][0]
        assert container["command"] == [
            "uvicorn",
            "ecommerce_agent.entrypoints.portfolio_demo:create_app",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--no-access-log",
        ]
        assert container["imagePullPolicy"] == "IfNotPresent"
        assert {e["name"]: e["value"] for e in container["env"]}[
            "ECOMMERCE_AGENT_RUNTIME_ROLE"
        ] == role
        assert {"requests", "limits"} <= container["resources"].keys()
        assert {"startupProbe", "livenessProbe", "readinessProbe"} <= container.keys()
        for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
            assert container[probe]["httpGet"]["httpHeaders"] == [
                {"name": "Host", "value": "127.0.0.1:18202"}
            ]
        assert pod["automountServiceAccountToken"] is False
    services = [item for item in items.values() if item["kind"] == "Service"]
    assert [
        item["metadata"]["name"] for item in services if item["spec"].get("type") == "NodePort"
    ] == ["api"]
    assert not any(item["metadata"]["name"].endswith("worker") for item in services)
    assert (
        items["Namespace", "agent-deepening"]["metadata"]["labels"]["agent-deepening.owner"]
        == "20261003"
    )
    assert (
        "@sha256:"
        in items["StatefulSet", "postgres"]["spec"]["template"]["spec"]["containers"][0]["image"]
    )
