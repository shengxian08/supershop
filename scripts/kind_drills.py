# ruff: noqa: RUF001 -- Chinese demo text and exact UI labels use Chinese punctuation.
"""Repeatable deployment, interruption and restore drills in the owned namespace."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import time
from pathlib import Path
from uuid import uuid4

from agent_protocol_demo import login, logout, task
from kind_environment import NAMESPACE, ROOT, Environment


async def drills(environment):
    environment.verify()
    out = ROOT / "artifacts/agent-deepening/kind"
    out.mkdir(parents=True, exist_ok=True)
    evidence = {
        "tier": "real-services",
        "model_quality": "unverified",
        "scope": "owned synthetic local kind",
        "started_at": time.time(),
        "observations": {},
    }

    def cmd(*args, **kwargs):
        return environment.command("-n", NAMESPACE, *args, **kwargs)

    def inspect(name):
        return json.loads(cmd("get", "deployment", name, "-o", "json"))

    def scale(name, count):
        cmd("scale", "deployment/" + name, "--replicas=" + str(count))
        cmd("rollout", "status", "deployment/" + name, "--timeout=90s")

    client = await login("customer")
    agent_count = inspect("agent-worker")["spec"]["replicas"]
    api_before = inspect("api")
    revision = api_before["metadata"]["annotations"]["deployment.kubernetes.io/revision"]
    try:
        # Every mutation uses the exact owned namespace/context; no current-context shortcuts.
        cmd(
            "patch",
            "deployment",
            "api",
            "--type=merge",
            "-p",
            json.dumps(
                {
                    "spec": {
                        "template": {
                            "metadata": {"annotations": {"agent-deepening.drill": uuid4().hex}}
                        }
                    }
                }
            ),
        )
        cmd("rollout", "status", "deployment/api", "--timeout=90s")
        assert (await client.get("/auth/session")).json()["authenticated"]
        rolled = inspect("api")
        assert rolled["metadata"]["annotations"]["deployment.kubernetes.io/revision"] != revision
        cmd("rollout", "undo", "deployment/api", "--to-revision=" + revision)
        cmd("rollout", "status", "deployment/api", "--timeout=90s")
        assert (await client.get("/auth/session")).json()["authenticated"]
        evidence["observations"]["rolling_rollback"] = {
            "before_revision": revision,
            "rolling_revision": rolled["metadata"]["annotations"][
                "deployment.kubernetes.io/revision"
            ],
            "after_revision": inspect("api")["metadata"]["annotations"][
                "deployment.kubernetes.io/revision"
            ],
            "browser_session_survived": True,
        }
        for count in (3, 1, agent_count):
            scale("agent-worker", count)
            result = await task(client, "shopping", "多条件选购：数码，预算500元人民币，比较候选")
            evidence["observations"].setdefault("scaling", []).append(
                {
                    "replicas": count,
                    "run_id": result["result"]["run_id"],
                    "repeated_admission_same_run": True,
                    "mode_conflict_rejected": True,
                }
            )
        # Stop regular claimers. A dedicated real worker with a slow synthetic runner
        # proves the persisted claim survives a hard pod interruption without replay.
        scale("agent-worker", 0)
        cmd("wait", "--for=delete", "pod", "-l", "app=agent-worker", "--timeout=60s")
        request_id = str(uuid4())
        body = {
            "message": "公开故障演练：在模型之前等待",
            "client_request_id": request_id,
            "task_mode": "shopping",
        }
        admitted = await client.post("/agent/requests", json=body)
        assert admitted.status_code == 202, admitted.text
        image = inspect("api")["spec"]["template"]["spec"]["containers"][0]["image"]
        name = "fault-worker-" + uuid4().hex[:8]
        labels = {"agent-deepening.owner": "20261003", "app": name}
        config = {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
            "data": {"fault_worker.py": (ROOT / "ops/kind/fault_worker.py").read_text()},
        }
        job = {
            "apiVersion": "batch/v1",
            "kind": "Job",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
            "spec": {
                "backoffLimit": 0,
                "activeDeadlineSeconds": 60,
                "template": {
                    "metadata": {"labels": labels},
                    "spec": {
                        "restartPolicy": "Never",
                        "automountServiceAccountToken": False,
                        "containers": [
                            {
                                "name": "fault-worker",
                                "image": image,
                                "imagePullPolicy": "IfNotPresent",
                                "command": ["python", "/drill/fault_worker.py"],
                                "envFrom": [
                                    {"configMapRef": {"name": "app-settings"}},
                                    {"secretRef": {"name": "synthetic-local-credentials"}},
                                ],
                                "resources": {
                                    "requests": {"cpu": "100m", "memory": "100Mi"},
                                    "limits": {"cpu": "1", "memory": "256Mi"},
                                },
                                "volumeMounts": [
                                    {"name": "drill", "mountPath": "/drill", "readOnly": True}
                                ],
                            }
                        ],
                        "volumes": [{"name": "drill", "configMap": {"name": name}}],
                    },
                },
            },
        }
        cmd(
            "apply",
            "-f",
            "-",
            input=json.dumps({"apiVersion": "v1", "kind": "List", "items": [config, job]}),
        )
        cmd("wait", "--for=condition=Ready", "pod", "-l", "app=" + name, "--timeout=60s")
        for _ in range(80):
            logs = cmd("logs", "job/" + name)
            if "synthetic_fault_claimed" in logs:
                break
            await asyncio.sleep(0.1)
        assert "synthetic_fault_claimed " + admitted.json()["run_id"] in logs, logs
        pods = json.loads(cmd("get", "pods", "-l", "app=" + name, "-o", "json"))["items"]
        assert (
            len(pods) == 1 and pods[0]["metadata"]["labels"]["agent-deepening.owner"] == "20261003"
        )
        uid = pods[0]["metadata"]["uid"]
        cmd("delete", "pod", pods[0]["metadata"]["name"], "--grace-period=0", "--force")
        scale("agent-worker", agent_count)
        for _ in range(100):
            state = (await client.get("/agent/requests/" + request_id)).json()
            if state.get("status") == "interrupted":
                break
            await asyncio.sleep(0.2)
        assert state["status"] == "interrupted" and state["failure_category"] == "INTERRUPTED", (
            state
        )
        replay = await client.post("/agent/requests", json=body)
        assert (
            replay.json()["run_id"] == admitted.json()["run_id"]
            and replay.json()["status"] == "interrupted"
        )
        evidence["observations"]["hard_pod_interruption"] = {
            "request_id": request_id,
            "run_id": state["run_id"],
            "deleted_pod_uid": uid,
            "claim_log": logs.strip(),
            "terminal_state": state,
            "replayed_same_interrupted_run": True,
            "runner": "controlled wait before tools; no real model or business write",
            "recovery": (
                "deadline reaper marks claimed task interrupted; "
                "existing stable receipts queried separately"
            ),
        }
        # Dump with PostgreSQL's own client. Restore into a separate random database.
        # Never overwrite or reset the source database.
        prefix = (*environment.prefix, "-n", NAMESPACE, "exec", "postgres-0", "--")
        dump = subprocess.run(
            [*prefix, "pg_dump", "-U", "agent_demo", "-d", "agent_deepening", "-Fc"],
            capture_output=True,
            check=True,
            timeout=60,
        ).stdout
        backup = out / "synthetic-local.dump"
        backup.write_bytes(dump)
        database = "agent_restore_" + uuid4().hex[:12]
        cmd("exec", "postgres-0", "--", "createdb", "-U", "agent_demo", database)
        subprocess.run(
            [
                *environment.prefix,
                "-n",
                NAMESPACE,
                "exec",
                "-i",
                "postgres-0",
                "--",
                "pg_restore",
                "-U",
                "agent_demo",
                "-d",
                database,
                "--exit-on-error",
            ],
            input=dump,
            capture_output=True,
            check=True,
            timeout=60,
        )
        query = (
            "SELECT 'products',count(*) FROM products "
            "UNION ALL SELECT 'runs',count(*) FROM agent_runs "
            "UNION ALL SELECT 'aftersale_proposals',count(*) FROM agent_aftersale_proposals "
            "UNION ALL SELECT 'policies',count(*) FROM agent_policies ORDER BY 1"
        )

        def counts(db):
            return cmd(
                "exec", "postgres-0", "--", "psql", "-U", "agent_demo", "-d", db, "-At", "-c", query
            ).strip()

        source, target = counts("agent_deepening"), counts(database)
        assert source == target, (source, target)
        evidence["observations"]["independent_restore"] = {
            "database": database,
            "dump_sha256": hashlib.sha256(dump).hexdigest(),
            "source_counts": source,
            "restored_counts": target,
            "source_untouched": True,
        }
        evidence["finished_at"] = time.time()
        (out / "drill-evidence.json").write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "rolling": "passed",
                    "rollback": "passed",
                    "scaling": "passed",
                    "pod_interruption": "passed",
                    "separate_database_restore": "passed",
                    "evidence": str(out / "drill-evidence.json"),
                }
            )
        )
    finally:
        try:
            scale("agent-worker", agent_count)
        finally:
            await logout(client)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kubeconfig", type=Path, required=True)
    parser.add_argument("--kubectl", default="kubectl")
    args = parser.parse_args()
    asyncio.run(drills(Environment(args.kubeconfig, args.kubectl)))


if __name__ == "__main__":
    main()
