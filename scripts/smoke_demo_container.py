"""Exercise the current Demo image over its published host port; clean owned resources."""

# Public Chinese Demo questions intentionally retain their native punctuation.
# ruff: noqa: RUF001

import argparse
import hashlib
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "enterprise-ecommerce-agent:phase2b-demo"


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def smoke() -> dict[str, object]:
    project = "ecommerce-agent-demo-smoke-" + uuid4().hex[:12]
    identity = "smoke-" + uuid4().hex
    port = _free_port()
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("ECOMMERCE_", "POSTGRES_", "APP_ENV", "COMPOSE_"))
    }
    password = secrets.token_hex(32)
    key_marker = "synthetic-smoke-key-" + uuid4().hex
    environment.update(
        {
            "POSTGRES_PASSWORD": password,
            "ECOMMERCE_DEMO_WORKSPACE_ID": identity,
            "ECOMMERCE_DEMO_PORT": str(port),
            "ECOMMERCE_AGENT_ENVIRONMENT": "demo",
            "APP_ENV": "demo",
            "ECOMMERCE_AGENT_DEMO_PROVIDER": "deterministic",
            "ECOMMERCE_AGENT_OPENAI_API_KEY": key_marker,
        }
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    evidence: dict[str, object] = {
        "project": project,
        "image": IMAGE,
        "host": "127.0.0.1",
        "port": port,
    }

    def docker(*arguments: str) -> str:
        result = subprocess.run(
            ["docker", *arguments],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        if result.returncode:
            raise RuntimeError("A Demo smoke Docker command failed.")
        return result.stdout

    def http(path: str, body: Mapping[str, object] | None = None) -> bytes:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
        )
        with opener.open(request, timeout=45) as response:
            if response.status != 200:
                raise RuntimeError("Unexpected Demo HTTP response.")
            return bytes(response.read(1_000_000))

    def wait_ready() -> None:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            try:
                for path in ["/health/live", "/health/ready", "/"]:
                    http(path)
                return
            except (OSError, urllib.error.URLError):
                time.sleep(0.25)
        raise RuntimeError("Demo host HTTP readiness deadline exceeded.")

    def verify_labels(kind: str, resource: str, field: str) -> None:
        labels = json.loads(docker(kind, "inspect", "--format", f"{{{{json {field}}}}}", resource))
        if (
            labels.get("com.docker.compose.project") != project
            or labels.get("com.ecommerce-agent.workspace") != identity
            or labels.get("com.ecommerce-agent.purpose") != "interactive-demo"
        ):
            raise RuntimeError("Demo smoke resource ownership mismatch.")

    with tempfile.TemporaryDirectory(prefix="ecommerce-demo-smoke-") as directory:
        env_file = Path(directory) / "runtime.env"
        env_file.write_text("POSTGRES_PASSWORD=" + password + "\n", encoding="ascii")
        compose = (
            "compose",
            "-f",
            str(ROOT / "compose.yaml"),
            "-p",
            project,
            "--env-file",
            str(env_file),
            "--profile",
            "demo",
        )

        def sql(statement: str) -> str:
            return docker(
                *compose,
                "exec",
                "-T",
                "demo-postgres",
                "psql",
                "-U",
                "ecommerce_demo",
                "-d",
                "ecommerce_demo",
                "-Atc",
                statement,
            ).strip()

        try:
            docker(*compose, "config", "--quiet")
            docker(*compose, "up", "--no-build", "-d", "app-demo")
            wait_ready()
            app = docker(*compose, "ps", "-q", "app-demo").strip()
            evidence["image_id"] = docker("inspect", "--format", "{{.Image}}", app).strip()
            evidence["uid"] = int(docker("exec", app, "id", "-u").strip())
            if evidence["uid"] == 0:
                raise RuntimeError("Demo must run as a non-root user.")
            runtime_environment = json.loads(
                docker("inspect", "--format", "{{json .Config.Env}}", app)
            )
            if any(
                item.split("=", 1)[0]
                in {"ECOMMERCE_AGENT_OPENAI_API_KEY", "ECOMMERCE_AGENT_OPENAI_MODEL"}
                for item in runtime_environment
            ):
                raise RuntimeError("Offline Demo inherited server model credentials.")
            evidence["offline_container_excludes_host_model_credentials"] = True
            manifest_program = (
                "import hashlib,json,pathlib; root=pathlib.Path('/app'); "
                "print(json.dumps({str(p.relative_to(root)):"
                "hashlib.sha256(p.read_bytes()).hexdigest() "
                "for p in sorted((root/'src').rglob('*.py'))}))"
            )
            image_source = json.loads(docker("exec", app, "python", "-c", manifest_program))
            local_source = {
                path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted((ROOT / "src").rglob("*.py"))
            }
            if image_source != local_source:
                raise RuntimeError("Demo image does not match the current source; rebuild it.")
            evidence["source_files_verified"] = len(local_source)
            bundle_program = (
                "import hashlib,json,pathlib; root=pathlib.Path('/app/frontend/dist'); "
                "print(json.dumps({str(p.relative_to(root)):"
                "hashlib.sha256(p.read_bytes()).hexdigest() "
                "for p in sorted(root.rglob('*')) if p.is_file()}))"
            )
            image_bundle = json.loads(docker("exec", app, "python", "-c", bundle_program))
            local_dist = ROOT / "frontend/dist"
            local_bundle = {
                path.relative_to(local_dist).as_posix(): hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
                for path in sorted(local_dist.rglob("*"))
                if path.is_file()
            }
            if not local_bundle or image_bundle != local_bundle:
                raise RuntimeError("Demo image bundle differs from the current local build.")
            evidence["bundle_files_verified"] = len(local_bundle)
            evidence["http"] = {path: 200 for path in ["/health/live", "/health/ready", "/"]}
            config = json.loads(http("/demo/config"))
            if (
                set(config) != {"environment", "provider", "deterministic", "notice"}
                or not config["deterministic"]
            ):
                raise RuntimeError("Unexpected public Demo configuration.")
            http("/assets/favicon.svg")
            prompt = "搜索耳机，查看商品详情，再查询订单 DEMO-10086 的详情和物流。"
            request = {"message": prompt, "client_request_id": str(uuid4())}
            result = json.loads(http("/agent/chat", request))
            if (
                result.get("status") != "success"
                or result.get("model_steps") != 5
                or result.get("tool_calls") != 4
            ):
                raise RuntimeError("Four-tool Demo request did not complete.")
            for expected in ["299.00", "259.00", "Demo Express"]:
                if expected not in result["answer"]:
                    raise RuntimeError("Demo answer did not contain actual expected fixture facts.")
            session_id = str(UUID(result["session_id"]))
            evidence["session_id"] = session_id
            evidence["run_id"] = str(UUID(result["run_id"]))
            evidence["trace_id"] = str(UUID(result["trace_id"]))
            replay = json.loads(http("/agent/chat", request))
            if replay["run_id"] != result["run_id"] or replay["replayed"] is not True:
                raise RuntimeError("Original request retry was not idempotent.")
            pair_sql = f"SELECT count(*) FROM conversation_turns WHERE session_id = '{session_id}'"
            if sql(pair_sql) != "2":
                raise RuntimeError("Demo did not persist exactly one complete pair.")
            evidence["four_tools_five_steps_and_complete_pair"] = True
            browser_result = subprocess.run(
                [
                    "node",
                    str(ROOT / "frontend/e2e/container-smoke.mjs"),
                    f"http://127.0.0.1:{port}",
                    session_id,
                    str(ROOT / "docs/reviews/phase2b/visuals"),
                ],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
            )
            if browser_result.returncode != 0 or sql(pair_sql) != "4":
                raise RuntimeError("Published-container browser persistence smoke failed.")
            evidence["published_container_browser_verified"] = True
            count_before = sql("SELECT count(*) FROM products")
            docker(*compose, "run", "--rm", "--no-deps", "demo-seed-a")
            docker(*compose, "run", "--rm", "--no-deps", "demo-seed-b")
            if sql("SELECT count(*) FROM products") != count_before:
                raise RuntimeError("Demo re-seeding changed the product count.")
            evidence["seed_idempotent"] = True
            docker(
                *compose,
                "run",
                "--rm",
                "--no-deps",
                "demo-migrate",
                "python",
                "-m",
                "alembic",
                "check",
            )
            evidence["alembic_check"] = True
            docker(*compose, "restart", "app-demo")
            wait_ready()
            restored = json.loads(http(f"/agent/sessions/{session_id}/turns"))
            if (
                len(restored["turns"]) != 2
                or restored["turns"][0]["messages"][1]["content"] != result["answer"]
            ):
                raise RuntimeError("Demo history did not survive an App restart.")
            http(
                "/agent/chat",
                {
                    "session_id": session_id,
                    "message": "查看订单 DEMO-10086 的物流。",
                    "client_request_id": str(uuid4()),
                },
            )
            if sql(pair_sql) != "6":
                raise RuntimeError("Restarted Demo did not continue the same session.")
            evidence["restart_and_continue_same_database"] = True
            metrics = http("/metrics").decode()
            if "tool_calls_total" not in metrics:
                raise RuntimeError("Demo metrics were not observed.")
            docker(*compose, "stop", "--timeout", "20", "app-demo")
            state = json.loads(docker("inspect", "--format", "{{json .State}}", app))
            # Docker logs may use either stream; capture both without emitting application payloads.
            logs_result = subprocess.run(
                ["docker", "logs", app],
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            logs = logs_result.stdout + logs_result.stderr
            if state["ExitCode"] != 0 or "Application shutdown complete." not in logs:
                raise RuntimeError("Demo graceful shutdown was not verified.")
            history = docker("history", "--no-trunc", "--format", "{{.CreatedBy}}", IMAGE)
            bundle = docker(
                "run",
                "--rm",
                "--entrypoint",
                "python",
                IMAGE,
                "-c",
                "from pathlib import Path; "
                "print(''.join(p.read_text() for p in Path('/app/frontend/dist').rglob('*.js')))",
            )
            if any(
                marker in text
                for marker in [password, key_marker, "postgresql+asyncpg://"]
                for text in [bundle, logs, metrics, history]
            ):
                raise RuntimeError("A private runtime marker reached a public artifact.")
            evidence["bundle_logs_metrics_history_runtime_markers_absent"] = True
            evidence["graceful_shutdown"] = True
        finally:
            for container in docker(
                "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"
            ).split():
                verify_labels("container", container, ".Config.Labels")
            for network in docker(
                "network", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"
            ).split():
                verify_labels("network", network, ".Labels")
            volumes = docker(
                "volume", "ls", "-q", "--filter", f"label=com.docker.compose.project={project}"
            ).split()
            for volume in volumes:
                verify_labels("volume", volume, ".Labels")
                if volume != project + "_demo_postgres_data":
                    raise RuntimeError("Unexpected Demo smoke volume; cleanup refused.")
            docker(*compose, "down", "--timeout", "20")
            for volume in volumes:
                docker("volume", "rm", volume)
            remaining = [
                docker(kind, "ls", "-q", "--filter", f"label=com.docker.compose.project={project}")
                for kind in ["container", "network", "volume"]
            ]
            if any(value.strip() for value in remaining):
                raise RuntimeError("Demo smoke cleanup left owned resources.")
            evidence["temporary_resources_removed"] = True
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path)
    options = parser.parse_args()
    try:
        evidence = smoke()
    except Exception:
        print("Demo smoke failed; inspect its owned local resource prefix and verification steps.")
        raise SystemExit(1) from None
    output = json.dumps(evidence, ensure_ascii=False, indent=2)
    if options.evidence:
        options.evidence.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
