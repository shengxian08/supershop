import asyncio
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.integration
def test_session_schema_is_present_with_scoped_keys(migrated_postgres_url: str) -> None:
    def check(connection: Connection) -> None:
        inspector = inspect(connection)
        tables = set(inspector.get_table_names())
        assert {"agent_sessions", "agent_runs", "conversation_turns"} <= tables
        assert inspector.get_pk_constraint("agent_sessions")["constrained_columns"] == [
            "tenant_id",
            "id",
        ]
        run_foreign_keys = inspector.get_foreign_keys("agent_runs")
        assert any(
            key["constrained_columns"]
            == ["tenant_id", "session_id", "customer_id", "actor_subject"]
            and key["referred_table"] == "agent_sessions"
            for key in run_foreign_keys
        )
        assert any(
            key["constrained_columns"] == ["tenant_id", "run_id", "session_id"]
            and key["referred_table"] == "agent_runs"
            for key in inspector.get_foreign_keys("conversation_turns")
        )

    async def run() -> None:
        engine = create_async_engine(migrated_postgres_url)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(check)
        finally:
            await engine.dispose()

    asyncio.run(run())


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mutation",
    [
        "UPDATE agent_runs SET status = 'unknown' WHERE id = :run",
        "UPDATE agent_runs SET status = 'succeeded' WHERE id = :run",
        "UPDATE agent_runs SET status = 'failed', completed_at = now() WHERE id = :run",
        "UPDATE agent_runs SET completed_at = now() WHERE id = :run",
        "UPDATE agent_runs SET model_step_count = -1 WHERE id = :run",
        "UPDATE agent_runs SET request_fingerprint = 'wrong' WHERE id = :run",
        "UPDATE agent_runs SET execution_deadline_at = started_at WHERE id = :run",
        "UPDATE agent_runs SET actor_subject = 'another' WHERE id = :run",
        "UPDATE agent_runs SET tenant_id = :foreign_tenant WHERE id = :run",
        "UPDATE agent_sessions SET version = -1 WHERE id = :session",
        "UPDATE agent_sessions SET version = 1001 WHERE id = :session",
        "UPDATE agent_sessions SET status = 'unknown' WHERE id = :session",
    ],
)
async def test_database_rejects_inconsistent_run_or_session(
    migrated_postgres_url: str,
    mutation: str,
) -> None:
    engine = create_async_engine(migrated_postgres_url)
    values = {
        name: uuid4()
        for name in ("tenant", "customer", "session", "run", "trace", "request", "foreign_tenant")
    }
    try:
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO tenants(id) VALUES (:tenant)"), values)
            await connection.execute(
                text("INSERT INTO customers(tenant_id,id) VALUES (:tenant,:customer)"), values
            )
            await connection.execute(
                text(
                    "INSERT INTO agent_sessions(tenant_id,id,customer_id,actor_subject,"
                    "version,status,"
                    "created_at,updated_at,last_activity_at) VALUES "
                    "(:tenant,:session,:customer,'subject',1,'active',now(),now(),now())"
                ),
                values,
            )
            await connection.execute(
                text(
                    "INSERT INTO agent_runs(tenant_id,id,session_id,customer_id,actor_subject,"
                    "trace_id,"
                    "client_request_id,request_fingerprint,status,session_version,started_at,"
                    "execution_deadline_at,created_at,updated_at,model_step_count,tool_call_count,retryable)"
                    " VALUES (:tenant,:run,:session,:customer,'subject',:trace,:request,"
                    "repeat('a',64),"
                    "'running',1,now(),now()+interval '40 seconds',now(),now(),0,0,false)"
                ),
                values,
            )
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(text(mutation), values)
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_database_enforces_client_request_and_turn_shape_constraints(
    migrated_postgres_url: str,
) -> None:
    engine = create_async_engine(migrated_postgres_url)
    values = {
        name: uuid4()
        for name in ("tenant", "customer", "session", "run", "trace", "request", "other")
    }
    try:
        async with engine.begin() as connection:
            await connection.execute(text("INSERT INTO tenants(id) VALUES (:tenant)"), values)
            await connection.execute(
                text("INSERT INTO customers(tenant_id,id) VALUES (:tenant,:customer)"), values
            )
            await connection.execute(
                text(
                    "INSERT INTO agent_sessions(tenant_id,id,customer_id,actor_subject,"
                    "version,status,"
                    "created_at,updated_at,last_activity_at) VALUES "
                    "(:tenant,:session,:customer,'subject',1,'active',now(),now(),now())"
                ),
                values,
            )
            await connection.execute(
                text(
                    "INSERT INTO agent_runs(tenant_id,id,session_id,customer_id,actor_subject,"
                    "trace_id,client_request_id,request_fingerprint,status,session_version,"
                    "started_at,execution_deadline_at,created_at,updated_at,model_step_count,"
                    "tool_call_count,retryable) VALUES (:tenant,:run,:session,:customer,'subject',"
                    ":trace,:request,repeat('a',64),"
                    "'running',1,now(),now()+interval '40 seconds',now(),now(),0,0,false)"
                ),
                values,
            )
            await connection.execute(
                text(
                    "UPDATE agent_runs SET status = 'interrupted', completed_at = now(), "
                    "failure_category = 'INTERRUPTED' WHERE tenant_id = :tenant AND id = :run"
                ),
                values,
            )
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO agent_runs(tenant_id,id,session_id,customer_id,actor_subject,"
                        "trace_id,client_request_id,request_fingerprint,status,session_version,"
                        "started_at,completed_at,execution_deadline_at,failure_category,created_at,"
                        "updated_at,model_step_count,"
                        "tool_call_count,retryable) VALUES "
                        "(:tenant,:other,:session,:customer,'subject',:trace,:request,repeat('b',64),"
                        "'interrupted',2,now(),now(),now()+interval '40 seconds','INTERRUPTED',"
                        "now(),now(),0,0,false)"
                    ),
                    values,
                )
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO conversation_turns(tenant_id,id,session_id,run_id,role,"
                        "content,sequence_no,created_at) VALUES (:tenant,:other,:session,:run,"
                        "'user',repeat('x',8001),1,now())"
                    ),
                    values,
                )
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO conversation_turns(tenant_id,id,session_id,run_id,role,"
                        "content,sequence_no,created_at) VALUES (:tenant,:other,:session,:run,"
                        "'assistant','x',0,now())"
                    ),
                    values,
                )
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO conversation_turns(tenant_id,id,session_id,run_id,role,"
                        "content,sequence_no,created_at) VALUES (:tenant,:other,:customer,:run,"
                        "'assistant','x',1,now())"
                    ),
                    values,
                )
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO conversation_turns(tenant_id,id,session_id,run_id,role,"
                        "content,sequence_no,created_at) VALUES (:tenant,:other,:session,:run,"
                        "'system','x',1,now())"
                    ),
                    values,
                )
        with pytest.raises(IntegrityError):
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO conversation_turns(tenant_id,id,session_id,run_id,role,"
                        "content,sequence_no,created_at) VALUES (:tenant,:other,:session,:run,"
                        "'assistant',repeat('x',32769),1,now())"
                    ),
                    values,
                )
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_upgrade_from_populated_phase1_head_preserves_legacy_rows(postgres_url: str) -> None:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", postgres_url)
    command.upgrade(config, "head")
    command.downgrade(config, "20260904_0003")
    command.upgrade(config, "20260904_0003")
    values = {"tenant": uuid4(), "customer": uuid4()}

    async def seed() -> None:
        engine = create_async_engine(postgres_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(text("INSERT INTO tenants(id) VALUES (:tenant)"), values)
                await connection.execute(
                    text("INSERT INTO customers(tenant_id,id) VALUES (:tenant,:customer)"), values
                )
        finally:
            await engine.dispose()

    async def count_customers() -> int:
        engine = create_async_engine(postgres_url)
        try:
            async with engine.connect() as connection:
                count = await connection.scalar(
                    text("SELECT count(*) FROM customers WHERE tenant_id = :tenant"), values
                )
                assert isinstance(count, int)
                return count
        finally:
            await engine.dispose()

    asyncio.run(seed())
    command.upgrade(config, "head")
    assert asyncio.run(count_customers()) == 1
    command.downgrade(config, "20260904_0003")
    command.upgrade(config, "head")
    assert asyncio.run(count_customers()) == 1
