"""Provision a dedicated, marked DML role without disclosing or rotating its password."""

import asyncio
import base64
import hashlib
import hmac
import re
import secrets

from sqlalchemy import text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from ecommerce_agent.infrastructure.database.models import Base
from ecommerce_agent.infrastructure.database.recovery import ensure_recovery_released
from ecommerce_agent.operations.checkpoints.contracts import GUARD_TABLE
from ecommerce_agent.operations.deployment.configuration import DeploymentError

MARKER = "commerce-runtime-v1:"
PROTECTED = (GUARD_TABLE, "alembic_version")


def _identifier(value: str | None) -> str:
    if value is None or re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", value) is None:
        raise DeploymentError()
    return '"' + value + '"'


def _binding(admin: str, runtime: str) -> tuple[URL, URL]:
    left, right = make_url(admin), make_url(runtime)
    if (
        left.drivername != "postgresql+asyncpg"
        or right.drivername != left.drivername
        or (left.host, left.port or 5432, left.database)
        != (right.host, right.port or 5432, right.database)
        or left.username == right.username
        or not (right.username or "").startswith("commerce_runtime")
        or left.query
        or right.query
    ):
        raise DeploymentError()
    _identifier(right.username)
    _identifier(right.database)
    # ASCII avoids differing SASLprep interpretations; spaces/control characters are disallowed.
    if (
        not right.password
        or not 24 <= len(right.password) <= 256
        or any(not 33 <= ord(character) <= 126 for character in right.password)
    ):
        raise DeploymentError()
    return left, right


def _verifier(password: str) -> str:
    salt = secrets.token_bytes(16)
    iterations = 16384
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"), salt, iterations)
    stored = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")
    encoded = [base64.b64encode(value).decode("ascii") for value in (salt, stored, server)]
    return f"SCRAM-SHA-256${iterations}:{encoded[0]}${encoded[1]}:{encoded[2]}"


async def _role(connection: AsyncConnection, name: str) -> bool:
    row = (
        (
            await connection.execute(
                text(
                    "SELECT r.rolcanlogin, r.rolinherit, r.rolsuper, r.rolcreatedb, "
                    "r.rolcreaterole, r.rolreplication, r.rolbypassrls, "
                    "shobj_description(r.oid, 'pg_authid') AS marker, "
                    "EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid) AS membership, "
                    "(EXISTS(SELECT 1 FROM pg_class WHERE relowner=r.oid) OR "
                    "EXISTS(SELECT 1 FROM pg_namespace WHERE nspowner=r.oid) OR "
                    "EXISTS(SELECT 1 FROM pg_database WHERE datdba=r.oid) OR "
                    "EXISTS(SELECT 1 FROM pg_proc WHERE proowner=r.oid) OR "
                    "EXISTS(SELECT 1 FROM pg_type WHERE typowner=r.oid)) AS ownership "
                    "FROM pg_roles r WHERE r.rolname=:name"
                ),
                {"name": name},
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        return False
    database = await connection.scalar(text("SELECT current_database()"))
    if (
        not row["rolcanlogin"]
        or row["marker"] != MARKER + str(database)
        or any(
            row[key]
            for key in (
                "rolinherit",
                "rolsuper",
                "rolcreatedb",
                "rolcreaterole",
                "rolreplication",
                "rolbypassrls",
                "membership",
                "ownership",
            )
        )
    ):
        raise DeploymentError("DEPLOYMENT_ROLE_UNSAFE")
    return True


async def verify_runtime(engine: AsyncEngine) -> None:
    try:
        async with asyncio.timeout(10), engine.connect() as connection:
            name = await connection.scalar(text("SELECT current_user"))
            if not isinstance(name, str) or not name.startswith("commerce_runtime"):
                raise DeploymentError()
            if not await _role(connection, name):
                raise DeploymentError()
            unsafe = await connection.scalar(
                text(
                    "SELECT has_schema_privilege('public', 'CREATE') OR "
                    "has_database_privilege(current_database(), 'CREATE,TEMP')"
                )
            )
            if unsafe:
                raise DeploymentError()
            for table in PROTECTED:
                if await connection.scalar(
                    text(
                        "SELECT has_table_privilege(:table, "
                        "'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER,REFERENCES') OR "
                        "has_any_column_privilege(:table, 'INSERT,UPDATE,REFERENCES')"
                    ),
                    {"table": "public." + table},
                ):
                    raise DeploymentError()
    except Exception:
        raise DeploymentError("DEPLOYMENT_ROLE_UNSAFE") from None


async def provision_runtime(admin_url: str, runtime_url: str) -> bool:
    admin_engine = runtime_engine = None
    try:
        admin, runtime = _binding(admin_url, runtime_url)
        admin_engine = create_async_engine(admin)
        runtime_engine = create_async_engine(runtime)
        await ensure_recovery_released(admin_engine)
        role, database = _identifier(runtime.username), _identifier(runtime.database)
        async with asyncio.timeout(40), admin_engine.begin() as connection:
            await connection.execute(text("SET LOCAL lock_timeout='5s'"))
            await connection.execute(text("SET LOCAL statement_timeout='30s'"))
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": MARKER + str(runtime.username)},
            )
            existing = await _role(connection, str(runtime.username))
            if existing:
                # Authenticate before modifying ACLs; an existing password is never reset.
                async with runtime_engine.connect() as login:
                    await login.execute(text("SELECT 1"))
            else:
                verifier = _verifier(str(runtime.password))
                # Driver SQL avoids SQLAlchemy interpreting SCRAM's ':' as a bind marker.
                await connection.exec_driver_sql(
                    f"CREATE ROLE {role} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE "
                    f"NOINHERIT NOREPLICATION NOBYPASSRLS PASSWORD '{verifier}'"
                )
                await connection.execute(
                    text(f"COMMENT ON ROLE {role} IS '{MARKER}{runtime.database}'")
                )
            await connection.execute(text(f"REVOKE ALL ON DATABASE {database} FROM PUBLIC"))
            await connection.execute(text(f"REVOKE ALL ON DATABASE {database} FROM {role}"))
            await connection.execute(text(f"GRANT CONNECT ON DATABASE {database} TO {role}"))
            await connection.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            await connection.execute(text(f"REVOKE ALL ON SCHEMA public FROM {role}"))
            await connection.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
            for name in sorted(set(Base.metadata.tables) | {"alembic_version"}):
                table = "public." + _identifier(name)
                await connection.execute(text(f"REVOKE ALL ON TABLE {table} FROM {role}"))
                permission = "SELECT" if name in PROTECTED else "SELECT,INSERT,UPDATE,DELETE"
                if name in PROTECTED:
                    await connection.execute(text(f"REVOKE ALL ON TABLE {table} FROM PUBLIC"))
                await connection.execute(text(f"GRANT {permission} ON TABLE {table} TO {role}"))
        await verify_runtime(runtime_engine)
        return not existing
    except Exception:
        raise DeploymentError("DEPLOYMENT_ROLE_PROVISION_FAILED") from None
    finally:
        for engine in (runtime_engine, admin_engine):
            if engine is not None:
                await engine.dispose()
