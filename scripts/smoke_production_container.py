"""Exercise a built production image with isolated PostgreSQL and exact cleanup.

Only Docker and the Python standard library are needed. The internal Docker
network has no external route. All credentials are disposable placeholders;
no model/JWKS/OTLP HTTP request is made. No other Docker object is removed.
"""

import argparse
import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from uuid import uuid4


def docker(
    *arguments: str, environment: dict[str, str] | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["docker", *arguments],
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
    )
    if check and result.returncode:
        # Docker errors can echo environment values; never print raw stderr.
        raise RuntimeError(f"Docker operation failed: {arguments[0]}")
    return result


def wait_postgres(name: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ready = docker(
            "exec", name, "pg_isready", "-U", "ecommerce_app", "-d", "ecommerce_agent", check=False
        )
        if ready.returncode == 0:
            return
        time.sleep(0.25)
    raise RuntimeError("Temporary PostgreSQL did not become ready.")


def wait_health(container: str, path: str) -> tuple[int, str]:
    deadline = time.monotonic() + 30
    # Internal networks intentionally do not publish host ports on some Docker
    # versions. Probe real HTTP inside the container without enabling egress.
    program = (
        "import json,sys,urllib.request; "
        "opener=urllib.request.build_opener(urllib.request.ProxyHandler({})); "
        "response=opener.open('http://127.0.0.1:8000'+sys.argv[1],timeout=2); "
        "print(json.dumps([response.status,response.read(131072).decode()]))"
    )
    while time.monotonic() < deadline:
        result = docker("exec", container, "python", "-c", program, path, check=False)
        if result.returncode == 0:
            status, body = json.loads(result.stdout)
            return int(status), str(body)
        time.sleep(0.25)
    raise RuntimeError("Production HTTP health check did not succeed.")


def smoke(image: str) -> dict[str, object]:
    prefix = "ecommerce-phase2a-smoke-" + uuid4().hex[:12]
    network, postgres, app = prefix + "-net", prefix + "-pg", prefix + "-app"
    created_containers: list[str] = []
    created_network = False
    volumes: list[str] = []
    environment = dict(os.environ)
    environment.update(
        {
            "POSTGRES_PASSWORD": secrets.token_hex(24),
            "ECOMMERCE_AGENT_ENVIRONMENT": "production",
            "ECOMMERCE_AGENT_OPENAI_API_KEY": "smoke-placeholder-not-a-real-key",
            "ECOMMERCE_AGENT_OPENAI_MODEL": "smoke-placeholder-model",
            "ECOMMERCE_AGENT_AUTH_ISSUER": "https://issuer.example.invalid",
            "ECOMMERCE_AGENT_AUTH_AUDIENCE": "ecommerce-agent",
            "ECOMMERCE_AGENT_AUTH_JWKS_URL": "https://issuer.example.invalid/jwks",
            "ECOMMERCE_AGENT_TELEMETRY_OTLP_ENDPOINT": "",
        }
    )
    environment["ECOMMERCE_AGENT_DATABASE_URL"] = (
        "postgresql+asyncpg://ecommerce_app:"
        + environment["POSTGRES_PASSWORD"]
        + "@"
        + postgres
        + ":5432/ecommerce_agent"
    )
    evidence: dict[str, object] = {"image": image, "resource_prefix": prefix}
    try:
        docker("network", "create", "--internal", network)
        created_network = True
        created_containers.append(postgres)
        docker(
            "run",
            "--pull=never",
            "-d",
            "--name",
            postgres,
            "--network",
            network,
            "-e",
            "POSTGRES_PASSWORD",
            "-e",
            "POSTGRES_USER=ecommerce_app",
            "-e",
            "POSTGRES_DB=ecommerce_agent",
            "postgres:16-alpine@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685",
            environment=environment,
        )
        mounts = json.loads(docker("inspect", "--format", "{{json .Mounts}}", postgres).stdout)
        volumes = [mount["Name"] for mount in mounts if mount["Type"] == "volume"]
        wait_postgres(postgres)
        for command in (("upgrade", "head"), ("check",)):
            migration_name = prefix + "-migration"
            if migration_name not in created_containers:
                created_containers.append(migration_name)
            docker(
                "run",
                "--pull=never",
                "--rm",
                "--name",
                migration_name,
                "--network",
                network,
                "-e",
                "ECOMMERCE_AGENT_DATABASE_URL",
                image,
                "alembic",
                *command,
                environment=environment,
            )
        evidence["migration_upgrade_and_check"] = True
        created_containers.append(app)
        # Only the explicit fixture configuration enters this container.
        env_flags = [
            argument
            for name in (
                "ENVIRONMENT",
                "OPENAI_API_KEY",
                "OPENAI_MODEL",
                "AUTH_ISSUER",
                "AUTH_AUDIENCE",
                "AUTH_JWKS_URL",
                "DATABASE_URL",
                "TELEMETRY_OTLP_ENDPOINT",
            )
            for argument in ("-e", "ECOMMERCE_AGENT_" + name)
        ]
        docker(
            "run",
            "--pull=never",
            "-d",
            "--name",
            app,
            "--network",
            network,
            *env_flags,
            image,
            "uvicorn",
            "ecommerce_agent.entrypoints.production:create_app",
            "--factory",
            "--host",
            "0.0.0.0",
            "--port",
            "8000",
            "--no-access-log",
            "--timeout-graceful-shutdown",
            "15",
            environment=environment,
        )
        evidence["http_probe_location"] = "production container loopback over HTTP"
        for path in ("/health/live", "/health/ready", "/metrics"):
            status, body = wait_health(app, path)
            if status != 200 or (path == "/metrics" and "auth_failures_total" not in body):
                raise RuntimeError("Unexpected production HTTP response.")
            evidence[path] = status
        uid = int(docker("exec", app, "id", "-u").stdout.strip())
        if uid == 0:
            raise RuntimeError("Production container must not run as root.")
        evidence["uid"] = uid
        docker("stop", "--time", "20", app)
        state = json.loads(docker("inspect", "--format", "{{json .State}}", app).stdout)
        log_result = docker("logs", app)
        logs = log_result.stdout + log_result.stderr
        if state["ExitCode"] != 0 or "Application shutdown complete." not in logs:
            raise RuntimeError("Production graceful shutdown was not confirmed.")
        evidence["graceful_shutdown"] = True
        evidence["exit_code"] = state["ExitCode"]
    finally:
        cleanup_ok = True
        for name in reversed(created_containers):
            existing = docker("container", "inspect", name, check=False)
            if existing.returncode == 0:
                cleanup_ok = (
                    docker("rm", "--force", "--volumes", name, check=False).returncode == 0
                    and cleanup_ok
                )
        if created_network:
            cleanup_ok = (
                docker("network", "rm", network, check=False).returncode == 0 and cleanup_ok
            )
        for volume in volumes:
            cleanup_ok = (
                docker("volume", "inspect", volume, check=False).returncode != 0 and cleanup_ok
            )
        evidence["temporary_resources_removed"] = cleanup_ok
        if not cleanup_ok:
            raise RuntimeError("Smoke cleanup failed; inspect resources with prefix " + prefix)
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default="enterprise-ecommerce-agent:phase2a")
    parser.add_argument("--evidence", type=Path)
    options = parser.parse_args()
    result = smoke(options.image)
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if options.evidence is not None:
        options.evidence.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
