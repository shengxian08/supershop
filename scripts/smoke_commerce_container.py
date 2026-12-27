"""Isolated Compose acceptance, including native encrypted backup and guarded recovery.

Only generated projects, volumes and synthetic credentials are used. No public egress,
provider requests, existing dotenv loading, or production resource changes.
"""

import argparse
import base64
import json
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

from smoke_production_container import docker, wait_health

ROOT = Path(__file__).resolve().parents[1]
STORAGE = "/var/lib/ecommerce/images"
ARCHIVE = "/var/lib/ecommerce/checkpoints/smoke.ecp"

ASSET_PROBE = """
import asyncio, hashlib, json, os, stat, sys
from pathlib import Path
from uuid import UUID
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from ecommerce_agent.operations.deployment.configuration import load_settings
from ecommerce_agent.infrastructure.media.files import FileBlobStore
from ecommerce_agent.media.assets import BlobKey

async def main():
    assert os.getuid() == 10001
    root=Path('/var/lib/ecommerce/images')
    assert stat.S_IMODE(root.stat().st_mode) == 0o700
    try:
        Path('/app/forbidden-write').write_text('must fail')
    except OSError:
        pass
    else:
        raise AssertionError('Root filesystem is writable')
    assert not Path('/run/secrets/commerce_admin_database').exists()
    assert not Path('/run/secrets/commerce_checkpoint_key').exists()
    key=BlobKey(UUID(sys.argv[2]), UUID(sys.argv[3]))
    data=b'synthetic-private-asset'
    digest=hashlib.sha256(data).hexdigest()
    store=FileBlobStore(root)
    settings=load_settings()
    engine=create_async_engine(settings.database_url.get_secret_value())
    try:
        async with engine.begin() as connection:
            if sys.argv[1] == 'write':
                await connection.execute(
                    text('INSERT INTO tenants(id) VALUES (:id)'), {'id':key.tenant_id})
                await store.put(key,data,digest)
            observed=await connection.scalar(
                text('SELECT id FROM tenants WHERE id=:id'), {'id':key.tenant_id})
            assert observed == key.tenant_id
        assert await store.get(key,len(data),digest) == data
    finally:
        await engine.dispose()
    print(json.dumps({'private_asset_and_database':True,'uid':os.getuid(),'root_readonly':True}))
asyncio.run(main())
"""


class Project:
    def __init__(self, directory: Path, name: str, web: str, ops: str, key: str) -> None:
        self.name, self.directory = name, directory
        directory.mkdir(mode=0o700)
        admin, runtime = secrets.token_hex(24), secrets.token_hex(24)
        application = {
            "openai_api_key": "synthetic-model-" + secrets.token_hex(16),
            "openai_model": "synthetic-model",
            "auth_issuer": "https://issuer.example.invalid",
            "auth_audience": "commerce-api",
            "auth_jwks_url": "https://issuer.example.invalid/jwks",
            "auth_browser_client_id": "synthetic-browser",
            "auth_browser_client_secret": "synthetic-oidc-" + secrets.token_hex(16),
            "auth_browser_origin": "https://shop.example.invalid",
            "auth_browser_authorization_url": "https://issuer.example.invalid/authorize",
            "auth_browser_token_url": "https://issuer.example.invalid/token",
            "auth_browser_csrf_key": secrets.token_hex(32),
        }
        files = {
            "postgres_password": admin,
            "admin_database": f"postgresql+asyncpg://commerce_admin:{admin}@postgres:5432/commerce",
            "runtime_database": f"postgresql+asyncpg://commerce_runtime:{runtime}@postgres:5432/commerce",
            "application.json": json.dumps(application),
            "checkpoint_key": key,
            "empty.env": "",
        }
        self.redactions = [admin, runtime, key, *files.values(), *application.values()]
        for name, value in files.items():
            path = directory / name
            path.write_text(value, encoding="utf-8")
            # Compose bind-file secrets retain host ownership on Linux. The containing
            # temporary directory is 0700; mounted files must be readable by UID 10001.
            path.chmod(0o444)
        self.environment = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("COMPOSE_", "COMMERCE_", "ECOMMERCE_", "POSTGRES_"))
        }
        self.environment.update(
            COMMERCE_SECRETS_DIR=str(directory),
            COMMERCE_WEB_IMAGE=web,
            COMMERCE_OPS_IMAGE=ops,
            COMMERCE_PORT="0",
        )
        self.override: dict[str, object] = {"networks": {"outbound": {"internal": True}}}
        self.override_path = directory / "override.json"
        self.write_override()

    def write_override(self) -> None:
        self.override_path.write_text(json.dumps(self.override), encoding="utf-8")

    def run(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                self.name,
                "--env-file",
                str(self.directory / "empty.env"),
                "-f",
                str(ROOT / "compose.commerce.yaml"),
                "-f",
                str(self.override_path),
                "--profile",
                "operations",
                *args,
            ],
            env=self.environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=180,
        )
        if check and result.returncode:
            diagnostic = result.stderr + result.stdout
            for value in self.redactions:
                if value:
                    diagnostic = diagnostic.replace(value, "[REDACTED]")
            raise RuntimeError(
                "Compose operation failed: "
                + args[0]
                + " in "
                + self.name
                + "\n"
                + diagnostic[-2000:]
            )
        return result

    def container(self, service: str) -> str:
        value = self.run("ps", "--all", "--quiet", service).stdout.strip()
        if not value or "\n" in value:
            raise RuntimeError("Expected exactly one service container.")
        return value

    def checkpoint(self, *args: str) -> dict[str, object]:
        result = self.run("run", "--rm", "--no-deps", "ops", "checkpoint", *args)
        value: dict[str, object] = json.loads(result.stdout)
        return value


def smoke(web: str, ops: str) -> dict[str, object]:
    prefix = "commerce-smoke-" + uuid4().hex[:12]
    evidence: dict[str, object] = {"resource_prefix": prefix}
    projects: list[Project] = []
    with tempfile.TemporaryDirectory(prefix=prefix + "-") as directory:
        root = Path(directory)
        key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        source = Project(root / "source", prefix + "-source", web, ops, key)
        target = Project(root / "target", prefix + "-target", web, ops, key)
        try:
            evidence["web_image_id"] = docker(
                "image", "inspect", "--format", "{{.Id}}", web
            ).stdout.strip()
            evidence["ops_image_id"] = docker(
                "image", "inspect", "--format", "{{.Id}}", ops
            ).stdout.strip()
            projects.append(source)
            source.run("up", "-d", "--no-build", "--pull", "never", "web")
            app = source.container("web")
            for path in ("/health/live", "/health/ready", "/metrics", "/app/"):
                status, body = wait_health(app, path)
                assert status == 200 and (path != "/app/" or "<html" in body.lower())
                evidence[path] = status
            unauthorized = docker(
                "exec",
                app,
                "python",
                "-c",
                (
                    "import urllib.request,urllib.error; "
                    "opener=urllib.request.build_opener(urllib.request.ProxyHandler({}));\n"
                    "try: opener.open('http://127.0.0.1:8000/agent/sessions',timeout=3)\n"
                    "except urllib.error.HTTPError as error: print(error.code)"
                ),
            )
            assert unauthorized.stdout.strip() == "401"
            evidence["unauthenticated_sessions"] = 401
            inspection = json.loads(docker("inspect", app).stdout)[0]
            assert inspection["HostConfig"]["ReadonlyRootfs"]
            assert inspection["HostConfig"]["CapDrop"] == ["ALL"]
            assert all("ECOMMERCE_" not in value for value in inspection["Config"]["Env"])
            for network in inspection["NetworkSettings"]["Networks"]:
                assert json.loads(docker("network", "inspect", network).stdout)[0]["Internal"]
            tenant, blob = str(uuid4()), str(uuid4())
            evidence["initial_storage"] = json.loads(
                docker(
                    "exec",
                    app,
                    "python",
                    "-c",
                    ASSET_PROBE,
                    "write",
                    tenant,
                    blob,
                ).stdout
            )
            source.run("up", "-d", "--no-deps", "--no-build", "--force-recreate", "web")
            app = source.container("web")
            wait_health(app, "/health/ready")
            evidence["recreated_storage"] = json.loads(
                docker(
                    "exec",
                    app,
                    "python",
                    "-c",
                    ASSET_PROBE,
                    "read",
                    tenant,
                    blob,
                ).stdout
            )
            source.run("stop", "web")
            assert json.loads(docker("inspect", app).stdout)[0]["State"]["ExitCode"] == 0
            evidence["backup"] = snapshot = source.checkpoint(
                "backup",
                "--storage",
                STORAGE,
                "--output",
                ARCHIVE,
                "--maintenance",
            )
            evidence["verify"] = source.checkpoint(
                "verify",
                "--input",
                ARCHIVE,
                "--workdir",
                "/var/lib/ecommerce/checkpoints",
            )
            projects.append(target)
            target.override["volumes"] = {
                "checkpoints": {"external": True, "name": source.name + "_checkpoints"},
            }
            target.write_override()
            target.run("up", "-d", "--wait", "--no-build", "--pull", "never", "postgres")
            evidence["restore"] = restored = target.checkpoint(
                "restore",
                "--input",
                ARCHIVE,
                "--storage",
                STORAGE + "/restored",
            )
            assert restored["state"] == "validated" and restored["recovery_required"]
            rejected = target.run("run", "--rm", "--no-deps", "migrate", check=False)
            assert rejected.returncode != 0 and "DEPLOYMENT_MIGRATION_FAILED" in rejected.stdout
            evidence["quarantine_blocks_migration"] = True
            target.run(
                "run",
                "--rm",
                "--no-deps",
                "--entrypoint",
                "python",
                "ops",
                "-c",
                "from pathlib import Path; "
                "Path('/var/lib/ecommerce/checkpoints/review.txt').write_text("
                "'Synthetic isolated acceptance: no providers configured; "
                "reconcile externally before production.')",
            )
            evidence["release"] = target.checkpoint(
                "release",
                "--storage",
                STORAGE + "/restored",
                "--checkpoint-id",
                str(snapshot["checkpoint_id"]),
                "--review-note-file",
                "/var/lib/ecommerce/checkpoints/review.txt",
            )
            target.override["services"] = {
                service: {
                    "volumes": [
                        {
                            "type": "volume",
                            "source": "images",
                            "target": STORAGE,
                            "volume": {"subpath": "restored"},
                        }
                    ]
                }
                for service in ("web", "ops")
            }
            target.write_override()
            target.run("up", "-d", "--no-build", "--pull", "never", "web")
            app = target.container("web")
            wait_health(app, "/health/ready")
            evidence["restored_storage"] = json.loads(
                docker(
                    "exec",
                    app,
                    "python",
                    "-c",
                    ASSET_PROBE,
                    "read",
                    tenant,
                    blob,
                ).stdout
            )
            target.run("stop", "web")
            evidence["external_provider_requests"] = False
        finally:
            cleaned = True
            for project in reversed(projects):
                result = project.run("down", "--volumes", "--remove-orphans", check=False)
                cleaned = result.returncode == 0 and cleaned
                for kind in ("container", "volume", "network"):
                    remaining = docker(
                        kind,
                        "ls",
                        "--quiet",
                        "--filter",
                        "label=com.docker.compose.project=" + project.name,
                    )
                    cleaned = not remaining.stdout.strip() and cleaned
            evidence["temporary_resources_removed"] = cleaned
            if not cleaned:
                raise RuntimeError("Exact project cleanup failed: " + prefix)
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web-image", default="ecommerce-commerce-web:local")
    parser.add_argument("--ops-image", default="ecommerce-commerce-ops:local")
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    evidence = smoke(args.web_image, args.ops_image)
    output = json.dumps(evidence, ensure_ascii=False, indent=2)
    args.evidence.write_text(output + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
