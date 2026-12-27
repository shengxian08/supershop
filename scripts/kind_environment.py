"""Deploy only the owned synthetic kind environment; never use the current context."""

import argparse
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
CLUSTER = "agent-deepening-20261003"
CONTEXT = "kind-" + CLUSTER
NAMESPACE = "agent-deepening"
OWNER = "20261003"
NODE = (
    "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed"
)


def execute(*args, input=None, timeout=300):
    result = subprocess.run(
        args, input=input, capture_output=True, text=True, encoding="utf-8", timeout=timeout
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout


class Environment:
    def __init__(self, kubeconfig, kubectl):
        self.prefix = (kubectl, "--kubeconfig", str(kubeconfig.resolve()), "--context", CONTEXT)

    def command(self, *args, **kwargs):
        return execute(*self.prefix, *args, **kwargs)

    def verify(self, allow_missing=False):
        cluster = json.loads(self.command("config", "view", "--minify", "-o", "json"))
        if cluster["contexts"][0]["name"] != CONTEXT or cluster["clusters"][0]["name"] != CONTEXT:
            raise ValueError("Only the task-owned kind context is allowed")
        server = urlsplit(cluster["clusters"][0].get("cluster", {}).get("server", ""))
        if (
            server.scheme != "https"
            or server.hostname != "127.0.0.1"
            or not server.port
            or server.username is not None
            or server.password is not None
            or server.path
            or server.query
            or server.fragment
        ):
            raise ValueError("Only an explicit HTTPS loopback kind API server is allowed")
        raw = self.command("get", "namespace", NAMESPACE, "--ignore-not-found", "-o", "json")
        if not raw:
            if allow_missing:
                return
            raise ValueError("Owned namespace has not been deployed")
        if json.loads(raw)["metadata"]["labels"].get("agent-deepening.owner") != OWNER:
            raise ValueError("Existing namespace is not owned by this task")

    def deploy(self, image=None):
        self.verify(allow_missing=True)
        items = json.loads((ROOT / "ops/kind/workloads.json").read_text())["items"]
        if image:
            for item in items:
                pod = item.get("spec", {}).get("template", {}).get("spec")
                if pod and item["kind"] in {"Job", "Deployment"}:
                    for container in pod["containers"] + pod.get("initContainers", []):
                        container["image"] = image
        migration_name = "migrate"
        if image:
            suffix = re.sub("[^a-z0-9-]", "-", image.split(":")[-1].lower())[-35:]
            migration_name = "migrate-" + suffix
            next(i for i in items if i["kind"] == "Job" and i["metadata"]["name"] == "migrate")[
                "metadata"
            ]["name"] = migration_name

        def apply(selected):
            self.command(
                "apply",
                "-f",
                "-",
                input=json.dumps({"apiVersion": "v1", "kind": "List", "items": selected}),
            )

        apply([i for i in items if i["kind"] not in {"Job", "Deployment"}])
        self.command("-n", NAMESPACE, "rollout", "status", "statefulset/postgres", "--timeout=180s")
        for name in (migration_name, "seed"):
            previous = self.command(
                "-n", NAMESPACE, "get", "job", name, "--ignore-not-found", "-o", "json"
            )
            if previous:
                status = json.loads(previous).get("status", {})
                if status.get("succeeded") != 1:
                    raise ValueError(
                        f"{name} already exists but has not succeeded; inspect its owned logs"
                    )
            else:
                apply([i for i in items if i["kind"] == "Job" and i["metadata"]["name"] == name])
                self.command(
                    "-n",
                    NAMESPACE,
                    "wait",
                    "--for=condition=complete",
                    "job/" + name,
                    "--timeout=150s",
                )
        apply([i for i in items if i["kind"] == "Deployment"])
        for role in ("api", "agent-worker", "business-worker"):
            self.command(
                "-n", NAMESPACE, "rollout", "status", "deployment/" + role, "--timeout=180s"
            )
        print(self.command("-n", NAMESPACE, "get", "deployments,pods,services", "-o", "wide"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "load", "deploy", "inspect"))
    parser.add_argument("--kubeconfig", type=Path, required=True)
    parser.add_argument("--kubectl", default="kubectl")
    parser.add_argument("--kind", default="kind")
    parser.add_argument("--image")
    args = parser.parse_args()
    environment = Environment(args.kubeconfig, args.kubectl)
    if args.action == "create":
        if args.kubeconfig.exists():
            raise ValueError("Existing task kubeconfig is preserved; use inspect/deploy")
        print(
            execute(
                args.kind,
                "create",
                "cluster",
                "--name",
                CLUSTER,
                "--config",
                str(ROOT / "ops/kind/cluster.yaml"),
                "--image",
                NODE,
                "--kubeconfig",
                str(args.kubeconfig),
                "--wait",
                "120s",
                timeout=600,
            )
        )
    elif args.action == "load":
        environment.verify(allow_missing=True)
        image = args.image or "agent-deepening-commerce:20261004-v11"
        print(execute(args.kind, "load", "docker-image", image, "--name", CLUSTER, timeout=600))
    elif args.action == "deploy":
        environment.deploy(args.image)
    else:
        environment.verify(allow_missing=True)
        print(environment.command("get", "nodes", "-o", "wide"))


if __name__ == "__main__":
    main()
