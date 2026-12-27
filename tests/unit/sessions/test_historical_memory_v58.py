"""Owner-bounded saved-row recovery without a database connection."""
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.sessions.models import SessionOwner
from tests.agent.runtime.test_historical_explanation_v58 import FIXTURE, SNAPSHOTS, T4, T5


@pytest.mark.asyncio
async def test_one_owned_recent_row_read_transports_t4_and_keeps_t5_latest() -> None:
    owner = SessionOwner(UUID(int=1), UUID(int=2), 'owned-subject')
    session_id = UUID(int=3)
    rows = tuple(SimpleNamespace(
        id=UUID(c['run_id']), presentation=c['presentation'], content=c['answer'])
        for c in reversed(FIXTURE['cases'][:6]))

    class SavedRows:
        def __init__(self) -> None:
            self.statements: list[Any] = []

        async def execute(self, statement: Any) -> Any:
            self.statements.append(statement)
            return rows

    database = SavedRows()
    store = PostgresSessionStore(None, run_timeout_seconds=30)  # type: ignore[arg-type]
    latest, history = await store._recommendation_memory(
        database, owner, session_id)  # type: ignore[arg-type]
    assert latest == SNAPSHOTS[4]
    assert SNAPSHOTS[3] in history
    assert SNAPSHOTS[5] not in history
    assert len(history) == 5
    assert len(database.statements) == 1
    compiled = database.statements[0].compile()
    params = compiled.params
    assert owner.tenant_id in params.values() and owner.customer_id in params.values()
    assert owner.subject in params.values() and session_id in params.values()
    assert params['param_1'] == 20
    query = str(compiled)
    for name in ('tenant_id', 'customer_id', 'actor_subject', 'session_id', 'status', 'role'):
        assert name in query
    # Selecting an arbitrary model UUID is a runtime operation and makes no query.
    from ecommerce_agent.agent.runtime.recommendation_history import resolve_explanation_source
    assert resolve_explanation_source(history, latest, UUID(int=999)) is None
    assert len(database.statements) == 1


@pytest.mark.asyncio
async def test_legacy_previous_interface_retains_its_single_latest_value() -> None:
    class SavedRows:
        async def execute(self, statement: Any) -> Any:
            case = FIXTURE['cases'][4]
            return (SimpleNamespace(id=T5.recommendation_source_run_id,
                                    presentation=case['presentation'], content=case['answer']),)

    store = PostgresSessionStore(None, run_timeout_seconds=30)  # type: ignore[arg-type]
    latest = await store._previous_recommendation(
        SavedRows(),  # type: ignore[arg-type]
        SessionOwner(UUID(int=1), UUID(int=2), 'owned'), UUID(int=3),
        source_run_id=T4.recommendation_source_run_id)
    assert latest == SNAPSHOTS[4]
