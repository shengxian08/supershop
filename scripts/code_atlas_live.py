"""Run the existing Portfolio Agent against a private local learning database."""

import argparse
import asyncio
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import asyncpg
from sqlalchemy.engine import URL

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".code-atlas-live"


def configuration() -> dict[str, object]:
    STATE.mkdir(exist_ok=True)
    path = STATE / "runtime.json"
    if not path.exists():
        # Exclusive creation prevents another launcher from replacing existing secrets.
        with path.open("x", encoding="utf-8") as stream:
            json.dump(
                {
                    "postgres_password": secrets.token_hex(24),
                    "session_key": secrets.token_hex(32),
                    "model_provider": "deterministic",
                },
                stream,
                indent=2,
            )
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or not isinstance(value.get("postgres_password"), str):
        raise RuntimeError("Invalid private Code Atlas configuration.")
    return value


def postgres_tools() -> Path:
    candidates = [os.environ.get("CODE_ATLAS_POSTGRES_BIN", ""), r"D:\PostgreSQL\bin"]
    command = shutil.which("initdb")
    if command:
        candidates.insert(0, str(Path(command).parent))
    programs = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "PostgreSQL"
    if programs.exists():
        candidates.extend(str(path / "bin") for path in sorted(programs.iterdir(), reverse=True))
    for value in candidates:
        path = Path(value)
        if value and (path / "initdb.exe").is_file() and (path / "pg_ctl.exe").is_file():
            return path
    raise RuntimeError("Native PostgreSQL tools were not found. Set CODE_ATLAS_POSTGRES_BIN.")


def command(args: list[str], *, env: dict[str, str] | None = None, quiet: bool = False) -> None:
    process = subprocess.Popen(
        args,
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.DEVNULL if quiet else None,
        stderr=subprocess.DEVNULL if quiet else None,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        returncode = process.wait()
    except KeyboardInterrupt:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        raise
    if returncode:
        raise RuntimeError(f"Code Atlas setup command failed: {Path(args[0]).name}")


async def database(port: int, password: str) -> None:
    connection = await asyncpg.connect(
        host="127.0.0.1",
        port=port,
        user="atlas_demo",
        password=password,
        database="postgres",
        timeout=5,
    )
    try:
        if not await connection.fetchval(
            "SELECT 1 FROM pg_database WHERE datname=$1", "atlas_demo"
        ):
            await connection.execute("CREATE DATABASE atlas_demo")
    finally:
        await connection.close()


def environment(config: dict[str, object], port: int, postgres_port: int) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("ECOMMERCE_AGENT_") and key != "APP_ENV"
    }
    url = URL.create(
        "postgresql+asyncpg",
        username="atlas_demo",
        password=str(config["postgres_password"]),
        host="127.0.0.1",
        port=postgres_port,
        database="atlas_demo",
    )
    env.update(
        {
            "APP_ENV": "portfolio-demo",
            "ECOMMERCE_AGENT_ENVIRONMENT": "demo",
            "ECOMMERCE_AGENT_DATABASE_URL": url.render_as_string(hide_password=False),
            "ECOMMERCE_AGENT_DEMO_STATIC_DIR": str(ROOT / "frontend" / "dist"),
            "ECOMMERCE_AGENT_IMAGE_STORAGE_DIR": str(STATE / "images"),
            "ECOMMERCE_AGENT_PORTFOLIO_DEMO_ORIGIN": f"http://127.0.0.1:{port}",
            "ECOMMERCE_AGENT_PORTFOLIO_DEMO_SESSION_KEY": str(config["session_key"]),
            "ECOMMERCE_AGENT_DEMO_PROVIDER": str(config.get("model_provider", "deterministic")),
            "ECOMMERCE_AGENT_AGENT_CONVERSATION_ENABLED": "true",
            "ECOMMERCE_AGENT_AGENT_MAX_STEPS": "24",
            "ECOMMERCE_AGENT_AGENT_MAX_TOOL_CALLS": "16",
            "ECOMMERCE_AGENT_AGENT_RUN_TIMEOUT_SECONDS": "120",
            "ECOMMERCE_AGENT_AGENT_MODEL_TIMEOUT_SECONDS": "45",
            "ECOMMERCE_AGENT_AGENT_TENANT_DAILY_TOKENS": "1000000000",
            "ECOMMERCE_AGENT_AGENT_OWNER_DAILY_TOKENS": "1000000000",
        }
    )
    if config.get("deepseek_api_key"):
        env["ECOMMERCE_AGENT_PORTFOLIO_DEEPSEEK_API_KEY"] = str(config["deepseek_api_key"])
    return env


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8002)
    parser.add_argument("--postgres-port", type=int, default=15434)
    parser.add_argument("--prepare-only", action="store_true")
    args = parser.parse_args()
    if not all(1024 <= value <= 65535 for value in (args.port, args.postgres_port)):
        raise RuntimeError("Invalid loopback ports.")
    config = configuration()
    data = STATE / "postgres"
    tools = postgres_tools()
    if not (data / "PG_VERSION").is_file():
        password_file = STATE / "init-password"
        try:
            password_file.write_text(str(config["postgres_password"]), encoding="utf-8")
            command(
                [
                    str(tools / "initdb.exe"),
                    "-D",
                    str(data),
                    "-U",
                    "atlas_demo",
                    "--auth=scram-sha-256",
                    "--encoding=UTF8",
                    "--locale=C",
                    f"--pwfile={password_file}",
                ],
                quiet=True,
            )
        finally:
            password_file.unlink(missing_ok=True)
    status = subprocess.run(
        [str(tools / "pg_ctl.exe"), "-D", str(data), "status"],
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    if status.returncode:
        command(
            [
                str(tools / "pg_ctl.exe"),
                "-D",
                str(data),
                "-l",
                str(STATE / "postgres.log"),
                "-o",
                f"-h 127.0.0.1 -p {args.postgres_port}",
                "-w",
                "start",
            ],
            quiet=True,
        )
    asyncio.run(database(args.postgres_port, str(config["postgres_password"])))
    env = environment(config, args.port, args.postgres_port)
    (STATE / "images").mkdir(exist_ok=True)
    command([sys.executable, "-m", "alembic", "upgrade", "head"], env=env)
    command([sys.executable, "scripts/seed_portfolio_demo.py"], env=env)
    print(f"Isolated Code Atlas database ready on 127.0.0.1:{args.postgres_port}.", flush=True)
    if args.prepare_only:
        return
    command(["npm.cmd" if os.name == "nt" else "npm", "--prefix", "frontend", "run", "build"])
    print(f"Live Agent: http://127.0.0.1:{args.port}/demo/learn?mode=live", flush=True)
    command(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "ecommerce_agent.entrypoints.portfolio_demo:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            str(args.port),
            "--no-access-log",
        ],
        env=env,
    )


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception as error:
        print(
            str(error) if isinstance(error, RuntimeError) else "Code Atlas local startup failed.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
