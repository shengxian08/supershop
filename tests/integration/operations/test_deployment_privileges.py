from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from ecommerce_agent.operations.deployment.configuration import DeploymentError
from ecommerce_agent.operations.deployment.privileges import provision_runtime, verify_runtime

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_runtime_login_can_write_business_but_cannot_change_schema_or_guard(
    migrated_postgres_url: str,
) -> None:
    role = "commerce_runtime_" + uuid4().hex[:10]
    password = "Synthetic-'password-" + uuid4().hex
    url = (
        make_url(migrated_postgres_url)
        .set(username=role, password=password)
        .render_as_string(hide_password=False)
    )
    assert await provision_runtime(migrated_postgres_url, url) is True
    assert await provision_runtime(migrated_postgres_url, url) is False
    engine = create_async_engine(url)
    try:
        await verify_runtime(engine)
        async with engine.begin() as connection:
            tenant_id = uuid4()
            await connection.execute(
                text("INSERT INTO tenants(id) VALUES (:id)"), {"id": tenant_id}
            )
            assert (
                await connection.scalar(
                    text("SELECT id FROM tenants WHERE id=:id"), {"id": tenant_id}
                )
                == tenant_id
            )
            await connection.execute(text("DELETE FROM tenants WHERE id=:id"), {"id": tenant_id})
            assert (
                await connection.scalar(text("SELECT count(*) FROM operational_recovery_state"))
                == 0
            )
        for sql in [
            "CREATE TABLE public.forbidden_runtime_ddl(id integer)",
            "UPDATE operational_recovery_state SET state='released'",
            "DELETE FROM operational_recovery_state",
            "UPDATE alembic_version SET version_num='invalid'",
            "CREATE ROLE forbidden_runtime_role",
            "SELECT rolpassword FROM pg_authid",
        ]:
            with pytest.raises(DBAPIError):
                async with engine.begin() as connection:
                    await connection.execute(text(sql))
        wrong = (
            make_url(url)
            .set(password="different-synthetic-password-" + uuid4().hex)
            .render_as_string(hide_password=False)
        )
        with pytest.raises(DeploymentError):
            await provision_runtime(migrated_postgres_url, wrong)
        await verify_runtime(engine)
        administrator = create_async_engine(migrated_postgres_url)
        try:
            async with administrator.begin() as connection:
                await connection.execute(
                    text(f'GRANT UPDATE(state) ON operational_recovery_state TO "{role}"')
                )
            with pytest.raises(DeploymentError):
                await verify_runtime(engine)
            assert await provision_runtime(migrated_postgres_url, url) is False
            await verify_runtime(engine)
        finally:
            await administrator.dispose()
    finally:
        await engine.dispose()


async def test_existing_unknown_or_privileged_role_is_not_taken_over(
    migrated_postgres_url: str,
) -> None:
    engine = create_async_engine(migrated_postgres_url)
    role = "commerce_runtime_" + uuid4().hex[:10]
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE ROLE "{role}" LOGIN CREATEDB'))
        url = (
            make_url(migrated_postgres_url)
            .set(username=role, password="synthetic-" + uuid4().hex)
            .render_as_string(hide_password=False)
        )
        with pytest.raises(DeploymentError):
            await provision_runtime(migrated_postgres_url, url)
        with pytest.raises(DeploymentError):
            await verify_runtime(engine)
        async with engine.connect() as connection:
            assert (
                await connection.scalar(
                    text("SELECT rolcreatedb FROM pg_roles WHERE rolname=:name"), {"name": role}
                )
                is True
            )
    finally:
        await engine.dispose()


async def test_admin_and_runtime_database_binding_must_match(migrated_postgres_url: str) -> None:
    with pytest.raises(DeploymentError):
        await provision_runtime(migrated_postgres_url, migrated_postgres_url)
    other = (
        make_url(migrated_postgres_url)
        .set(database="other", username="commerce_runtime", password="a" * 32)
        .render_as_string(hide_password=False)
    )
    with pytest.raises(DeploymentError):
        await provision_runtime(migrated_postgres_url, other)
