"""Production composition E2E: only model HTTP, JWKS HTTP and OTLP exporter are simulated."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from io import StringIO
from typing import cast
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

import ecommerce_agent.bootstrap as bootstrap
from ecommerce_agent.agent.models.tasks import TASK_INSTRUCTIONS
from ecommerce_agent.agent.runtime.context import DIALOGUE_INSTRUCTIONS
from ecommerce_agent.core.settings import AppEnvironment, Settings
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    AgentSessionRow,
    ConversationTurnRow,
    CustomerRow,
)
from ecommerce_agent.infrastructure.database.session import (
    DatabaseOptions,
    build_async_engine,
    build_session_factory,
)
from ecommerce_agent.infrastructure.database.session_store import PostgresSessionStore
from ecommerce_agent.observability.logging import JsonFormatter
from ecommerce_agent.sessions.models import SessionOwner
from tests.integration.api.test_openai_agent_chat import (
    JsonStream,
    checked_out_connections,
    first_provider_response,
    second_provider_response,
    seed_orders,
)
from tests.integration.ordering_data import CUSTOMER_A, CUSTOMER_B, TENANT_A, TENANT_B
from tests.integration.sessions.test_session_store import command

_ISSUER = "https://phase2a-issuer.example.test"
_AUDIENCE = "phase2a-ecommerce"
_SUBJECT = "phase2a-private-verified-subject"
_KEY_SENTINEL = "sk-phase2a-private-test-key"
_PROMPT = "phase2a-private-prompt: order 10086?"
_FOLLOWUP = "phase2a-private-followup"


@asynccontextmanager
async def app_lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Assertions belong to the test, outside the production ASGI receive loop.
    # Re-raise assertion failures after real lifespan cleanup so its deliberate
    # exception sanitization does not obscure which test assertion failed.
    failure: Exception | None = None
    async with app.router.lifespan_context(app):
        try:
            yield
        except Exception as error:
            failure = error
    if failure is not None:
        raise failure


def answer_response(answer: str) -> dict[str, object]:
    return {
        "object": "response",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg_phase2a_answer",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": answer, "annotations": []}],
            }
        ],
    }


@dataclass(repr=False)
class ProductionHarness:
    database_url: str
    key: rsa.RSAPrivateKey = field(
        default_factory=lambda: rsa.generate_private_key(
            public_exponent=65537,
            key_size=2048,
        )
    )
    engines: list[AsyncEngine] = field(default_factory=list)
    clients: list[httpx.AsyncClient] = field(default_factory=list)
    exporters: list[InMemorySpanExporter] = field(default_factory=list)
    model_inputs: list[dict[str, object]] = field(default_factory=list)
    checked_out: list[int] = field(default_factory=list)
    responses: list[dict[str, object]] = field(default_factory=list)
    entered: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)
    block_call: int | None = None

    def token(
        self,
        *,
        tenant_id: UUID = TENANT_A,
        customer_id: UUID = CUSTOMER_A,
        subject: str = _SUBJECT,
    ) -> str:
        return jwt.encode(
            {
                "iss": _ISSUER,
                "aud": _AUDIENCE,
                "tenant_id": str(tenant_id),
                "customer_id": str(customer_id),
                "sub": subject,
                "exp": (datetime.now(UTC) + timedelta(minutes=5)).timestamp(),
                "nbf": (datetime.now(UTC) - timedelta(seconds=1)).timestamp(),
            },
            self.key,
            algorithm="RS256",
            headers={"kid": "phase2a-key"},
        )

    def headers(self, **claims: object) -> dict[str, str]:
        return {"Authorization": "Bearer " + self.token(**claims)}  # type: ignore[arg-type]

    def capture_engine(self, options: DatabaseOptions) -> AsyncEngine:
        engine = build_async_engine(options)
        self.engines.append(engine)
        return engine

    async def model_handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.openai.com"
        self.model_inputs.append(json.loads(request.content))
        # A global instantaneous count can include an unrelated durable worker poll.
        # Hold the simulated provider response and allow short DB work to finish.
        # A transaction retained across provider I/O cannot drain during this wait;
        # preserve its nonzero count so the existing zero-connection assertions fail.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 0.25
        count = checked_out_connections(self.engines[-1])
        while count and loop.time() < deadline:
            await asyncio.sleep(0.005)
            count = min(count, checked_out_connections(self.engines[-1]))
        self.checked_out.append(count)
        if len(self.model_inputs) == self.block_call:
            self.entered.set()
            await self.release.wait()
        assert self.responses, "Unexpected extra model call"
        return httpx.Response(200, stream=JsonStream(self.responses.pop(0)))

    def model_client(self) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.model_handler))
        self.clients.append(client)
        return client

    def jwks_client(self, timeout_seconds: float) -> httpx.AsyncClient:
        document = cast(
            dict[str, object],
            json.loads(
                jwt.algorithms.RSAAlgorithm.to_jwk(
                    self.key.public_key(),
                )
            ),
        )
        document.update(kid="phase2a-key", use="sig", alg="RS256")
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, stream=JsonStream({"keys": [document]})),
            )
        )
        self.clients.append(client)
        return client

    def exporter(self, *, client: httpx.Client, endpoint: str) -> InMemorySpanExporter:
        exporter = InMemorySpanExporter()
        self.exporters.append(exporter)
        return exporter

    def app(self) -> FastAPI:
        return bootstrap.create_production_app(
            settings=Settings(
                environment=AppEnvironment.PRODUCTION,
                database_url=SecretStr(self.database_url),
                openai_api_key=SecretStr(_KEY_SENTINEL),
                openai_model="phase2a-test-model",
                auth_issuer=_ISSUER,
                auth_audience=_AUDIENCE,
                auth_jwks_url=_ISSUER + "/jwks",
                telemetry_otlp_endpoint="https://collector.example.test/v1/traces",
            )
        )


@pytest.fixture
def production_logs() -> Iterator[StringIO]:
    logger = logging.getLogger("ecommerce_agent")
    old_handlers, old_level, old_propagate = list(logger.handlers), logger.level, logger.propagate
    output = StringIO()
    handler = logging.StreamHandler(output)
    handler.setFormatter(JsonFormatter(production_safe=True))
    logger.handlers[:] = [handler]
    logger.setLevel(logging.INFO)
    logger.propagate = False
    try:
        yield output
    finally:
        created = [item for item in logger.handlers if item not in old_handlers]
        logger.handlers[:] = old_handlers
        logger.setLevel(old_level)
        logger.propagate = old_propagate
        for item in created:
            item.close()


def install_remote_stubs(monkeypatch: pytest.MonkeyPatch, harness: ProductionHarness) -> None:
    # Observe a real engine pool without replacing persistence.
    monkeypatch.setattr(bootstrap, "build_async_engine", harness.capture_engine)
    monkeypatch.setattr(bootstrap, "_build_openai_http_client", harness.model_client)
    monkeypatch.setattr(bootstrap, "_build_jwks_http_client", harness.jwks_client)
    monkeypatch.setattr(bootstrap, "SafeOtlpHttpExporter", harness.exporter)


async def seed_production_owners(database_url: str) -> None:
    await seed_orders(database_url)
    engine = build_async_engine(DatabaseOptions(url=database_url))
    try:
        async with build_session_factory(engine)() as session, session.begin():
            session.add(CustomerRow(tenant_id=TENANT_A, id=CUSTOMER_B))
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_production_completed_rounds_survive_restart_with_private_scoped_observability(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
) -> None:
    await seed_production_owners(migrated_postgres_url)
    harness = ProductionHarness(migrated_postgres_url)
    harness.responses.append(first_provider_response())
    harness.block_call = 2
    install_remote_stubs(monkeypatch, harness)
    first_app = harness.app()
    headers = harness.headers()
    async with (
        app_lifespan(first_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(first_app),
            base_url="http://test",
        ) as client,
    ):
        assert (await client.get("/health/live")).status_code == 200
        assert (await client.get("/health/ready")).status_code == 200
        pending = asyncio.create_task(
            client.post(
                "/agent/chat",
                headers=headers,
                json={"message": _PROMPT, "client_request_id": str(uuid4())},
            )
        )
        ready = False
        try:
            await asyncio.wait_for(harness.entered.wait(), timeout=5)
            # The default request now routes to aftersales. Respond with facts
            # from the actual scoped tool output, not an unverified English claim.
            tool_inputs = harness.model_inputs[1]["input"]
            assert isinstance(tool_inputs, list)
            outputs = [item for item in tool_inputs if item.get("type") == "function_call_output"]
            assert len(outputs) == 1
            observation = json.loads(outputs[0]["output"])
            assert observation["status"] == "success"
            assert outputs[0]["call_id"] == observation["tool_call_id"]
            supported_facts = [
                {
                    "tool_call_id": observation["tool_call_id"],
                    "path": path,
                    "value": observation["output"][path],
                }
                for path in ("order_no", "status")
            ]
            harness.responses.append(
                answer_response(
                    json.dumps(
                        {
                            "outcome": "answer",
                            "content": "已核对当前订单状态。",
                            "constraints": {},
                            "facts": supported_facts,
                        },
                        ensure_ascii=False,
                    )
                )
            )
            ready = True
        finally:
            harness.release.set()
            if not ready:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        response = await pending
        assert response.status_code == 200, response.text
        first = response.json()
        assert first["trace_id"] == response.headers["x-trace-id"]
        assert "10086" in first["answer"] and "已发货" in first["answer"]
        task = next(
            block["data"]
            for block in first["presentation"]["blocks"]
            if block["kind"] == "agent_task"
        )
        assert task["task_mode"] == "aftersales" and task["outcome"] == "verified"
        assert task["free_text_support"] == "unverified" and task["issues"] == []
        assert [
            {key: fact[key] for key in ("tool_call_id", "path", "value")} for fact in task["facts"]
        ] == supported_facts
        assert all(fact["tool_name"] == "get_order_status" for fact in task["facts"])
        assert task["facts"][1]["display_value"] == "已发货"
        assert first["model_steps"] == 2 and first["tool_calls"] == 1
        assert first["session_id"] and first["run_id"]
        tool_inputs = harness.model_inputs[1]["input"]
        assert isinstance(tool_inputs, list)
        outputs = [item for item in tool_inputs if item.get("type") == "function_call_output"]
        assert len(outputs) == 1
        observation = json.loads(outputs[0]["output"])
        assert observation["status"] == "success"
        assert observation["tool_name"] == "get_order_status"
        assert observation["output"] == {
            "order_no": "10086",
            "status": "shipped",
            "shipment": {
                "carrier": "SF Express",
                "tracking_number": "SF1234567890",
                "status": "in_transit",
                "latest_event": {
                    "description": "Arrived at Shanghai distribution center",
                    "occurred_at": "2026-08-31T02:30:00Z",
                    "location": "Shanghai",
                },
                "estimated_delivery_at": "2026-09-01T10:00:00Z",
            },
        }
    assert all(client.is_closed for client in harness.clients)
    assert harness.checked_out == [0, 0]

    harness.responses.append(answer_response("phase2a followup answer"))
    second_app = harness.app()
    async with (
        app_lifespan(second_app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(second_app),
            base_url="http://test",
        ) as client,
    ):
        response = await client.post(
            "/agent/chat",
            headers=headers,
            json={
                "message": _FOLLOWUP,
                "session_id": first["session_id"],
                "client_request_id": str(uuid4()),
            },
        )
        assert response.status_code == 200, response.text
        second = response.json()
        assert second["session_id"] == first["session_id"]
        assert second["run_id"] != first["run_id"]
        assert second["answer"] == "phase2a followup answer"
        new_input = harness.model_inputs[2]["input"]
        assert isinstance(new_input, list)
        history_text = json.dumps(new_input, ensure_ascii=False)
        assert _PROMPT in history_text and _FOLLOWUP in history_text
        assert (
            "encrypted_content" not in history_text and "function_call_output" not in history_text
        )
        # Responses sends the system prompt in its separate instructions field.
        first_instructions = str(harness.model_inputs[0]["instructions"])
        next_instructions = str(harness.model_inputs[2]["instructions"])
        first_base = first_instructions.split("<SESSION_REFERENCE_DATA>")[0]
        next_base = next_instructions.split("<SESSION_REFERENCE_DATA>")[0]
        # Only the automatically selected task guidance differs; the generic
        # followup retains the same system and reference-privacy instructions.
        assert TASK_INSTRUCTIONS["aftersales"] in first_base
        assert TASK_INSTRUCTIONS["aftersales"] not in next_base
        assert (
            first_base.replace("\n\n" + TASK_INSTRUCTIONS["aftersales"], "", 1).replace(
                "\n\n"
                + DIALOGUE_INSTRUCTIONS
                + '\nCURRENT_DIALOGUE_DATA: {"intent": "order_lookup", '
                '"constraints": {}, "preference_fields": []}',
                "",
                1,
            )
            == next_base
        )
        assert '"order_numbers":[]' in first_instructions
        assert '"order_numbers":["10086"]' in next_instructions
        assert "SF12345678" not in next_instructions
        assert "SF Express" not in next_instructions
        assert harness.model_inputs[2]["instructions"]
        assert [item["role"] for item in new_input] == ["user", "assistant", "user"]
        assert new_input[1]["content"] == first["answer"]
        session_detail = await client.get(f"/agent/sessions/{first['session_id']}", headers=headers)
        assert session_detail.status_code == 200
        assert len(session_detail.json()["messages"]) == 4
        assert session_detail.json()["messages"] == [
            {"role": "user", "content": _PROMPT},
            {"role": "assistant", "content": first["answer"]},
            {"role": "user", "content": _FOLLOWUP},
            {"role": "assistant", "content": second["answer"]},
        ]
        assert session_detail.json()["history_truncated"] is False
        runs_response = await client.get(
            f"/agent/sessions/{first['session_id']}/runs", headers=headers
        )
        assert [run["run_id"] for run in runs_response.json()["runs"]] == [
            first["run_id"],
            second["run_id"],
        ]
        for foreign in (
            harness.headers(tenant_id=TENANT_B),
            harness.headers(customer_id=CUSTOMER_B),
            harness.headers(subject="another-private-subject"),
        ):
            for suffix in ("", "/runs"):
                denied = await client.get(
                    f"/agent/sessions/{first['session_id']}{suffix}", headers=foreign
                )
                missing = await client.get(f"/agent/sessions/{uuid4()}{suffix}", headers=foreign)
                assert denied.status_code == missing.status_code == 404
                assert denied.json()["error"] == missing.json()["error"]
            denied_chat = await client.post(
                "/agent/chat",
                headers=foreign,
                json={
                    "message": "private-foreign",
                    "session_id": first["session_id"],
                },
            )
            assert denied_chat.status_code == 404
        metrics = await client.get("/metrics")
        assert metrics.status_code == 200
        assert 'agent_runs_total{status="ok"} 1.0' in metrics.text
        assert not any(
            name in metrics.text
            for name in (
                "session_id",
                "run_id",
                "customer_id",
                "tenant_id",
                "order_no",
                "subject",
            )
        )
    assert all(client.is_closed for client in harness.clients)
    assert harness.checked_out == [0, 0, 0]
    assert len(harness.model_inputs) == 3
    assert len(harness.engines) == 2 and harness.engines[0] is not harness.engines[1]

    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    try:
        async with build_session_factory(engine)() as database:
            runs = tuple(
                await database.scalars(select(AgentRunRow).order_by(AgentRunRow.session_version))
            )
            turns = tuple(
                await database.scalars(
                    select(ConversationTurnRow).order_by(ConversationTurnRow.sequence_no)
                )
            )
            sessions = tuple(await database.scalars(select(AgentSessionRow)))
        assert len(runs) == 2 and len(turns) == 4 and len(sessions) == 1
        assert all(
            run.tenant_id == TENANT_A
            and run.customer_id == CUSTOMER_A
            and run.actor_subject == _SUBJECT
            and run.status == "succeeded"
            for run in runs
        )
        assert [run.session_version for run in runs] == [1, 2]
        assert [(run.task_mode, run.auto_task_mode) for run in runs] == [
            ("aftersales", True),
            (None, True),
        ]
        assert [turn.sequence_no for turn in turns] == [1, 2, 3, 4]
        assert "encrypted_content" not in str([turn.content for turn in turns])
    finally:
        await engine.dispose()
    spans = tuple(span for exporter in harness.exporters for span in exporter.get_finished_spans())
    assert {span.name for span in spans} >= {
        "http.request",
        "agent.session",
        "agent.run",
        "model.step",
        "tool.execution",
        "database.persistence",
        "readiness.probe",
    }
    log_output = production_logs.getvalue()
    span_output = str([span.attributes for span in spans])
    for secret in (
        headers["Authorization"].removeprefix("Bearer "),
        _PROMPT,
        _FOLLOWUP,
        _KEY_SENTINEL,
        _SUBJECT,
        "SF1234567890",
        "SF Express",
        "encrypted-reasoning",
        '"order_no"',
        migrated_postgres_url,
        str(TENANT_A),
        str(CUSTOMER_A),
    ):
        assert secret not in log_output
        assert secret not in span_output
    assert all(not span.events for span in spans)
    assert (
        first["run_id"] in log_output
        and first["session_id"] in log_output
        and first["trace_id"] in log_output
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_production_concurrent_duplicate_creates_one_run_and_replays_after_completion(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
) -> None:
    await seed_production_owners(migrated_postgres_url)
    harness = ProductionHarness(migrated_postgres_url)
    harness.responses.extend(
        (answer_response("initial answer"), first_provider_response(), second_provider_response())
    )
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://test",
            headers=harness.headers(),
        ) as client,
    ):
        initial = await client.post("/agent/chat", json={"message": "initial"})
        assert initial.status_code == 200, initial.text
        session_id = initial.json()["session_id"]
        payload = {"message": _PROMPT, "session_id": session_id, "client_request_id": str(uuid4())}
        harness.block_call = 2
        first_task = asyncio.create_task(client.post("/agent/chat", json=payload))
        try:
            await asyncio.wait_for(harness.entered.wait(), timeout=5)
            duplicate = await client.post("/agent/chat", json=payload)
            assert duplicate.status_code == 409
            assert duplicate.json()["error"]["code"] == "REQUEST_IN_PROGRESS"
            busy = await client.post(
                "/agent/chat", json={**payload, "client_request_id": str(uuid4())}
            )
            assert busy.status_code == 409
            assert busy.json()["error"]["code"] == "SESSION_BUSY"
        finally:
            harness.release.set()
        finished = await first_task
        assert finished.status_code == 200, finished.text
        replay = await client.post("/agent/chat", json=payload)
        assert replay.status_code == 200
        assert replay.json()["replayed"] is True
        assert replay.json()["run_id"] == finished.json()["run_id"]
        assert replay.json()["answer"] == finished.json()["answer"]
        assert replay.json()["trace_id"] == replay.headers["x-trace-id"]
        assert replay.json()["trace_id"] != finished.json()["trace_id"]
        conflict = await client.post("/agent/chat", json={**payload, "message": "different"})
        assert (
            conflict.status_code == 409 and conflict.json()["error"]["code"] == "REQUEST_CONFLICT"
        )
        runs = await client.get(f"/agent/sessions/{session_id}/runs")
        assert len(runs.json()["runs"]) == 2
        assert len(harness.model_inputs) == 3
        assert harness.checked_out == [0, 0, 0]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_failed_cancelled_and_expired_runs_preserve_completed_history(
    migrated_postgres_url: str,
    monkeypatch: pytest.MonkeyPatch,
    production_logs: StringIO,
) -> None:
    await seed_production_owners(migrated_postgres_url)
    harness = ProductionHarness(migrated_postgres_url)
    harness.responses.extend(
        (answer_response("completed answer"), {}, answer_response("new answer"))
    )
    install_remote_stubs(monkeypatch, harness)
    app = harness.app()
    async with (
        app_lifespan(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app),
            base_url="http://test",
            headers=harness.headers(),
        ) as client,
    ):
        unauthorized = await client.post(
            "/agent/chat",
            headers={"Authorization": "Bearer invalid"},
            json={"message": "private-unauthorized"},
        )
        assert unauthorized.status_code == 401
        initial = await client.post("/agent/chat", json={"message": "completed user"})
        assert initial.status_code == 200
        session_id = initial.json()["session_id"]
        injection = await client.post(
            "/agent/chat",
            json={
                "message": "private-injected",
                "session_id": session_id,
                "tenant_id": str(TENANT_B),
            },
        )
        assert injection.status_code == 422
        failed_payload = {
            "message": "private-failed-prompt",
            "session_id": session_id,
            "client_request_id": str(uuid4()),
        }
        failed = await client.post("/agent/chat", json=failed_payload)
        assert failed.status_code == 502
        assert failed.json()["error"]["code"] == "MODEL_PROVIDER_FAILED"
        replay = await client.post("/agent/chat", json=failed_payload)
        assert replay.status_code == 502 and replay.json()["replayed"] is True
        assert replay.json()["run_id"] == failed.json()["run_id"]
        assert len(harness.model_inputs) == 2
        cancelled_payload = {
            "message": "private-cancelled-prompt",
            "session_id": session_id,
            "client_request_id": str(uuid4()),
        }
        harness.block_call = 3
        pending = asyncio.create_task(client.post("/agent/chat", json=cancelled_payload))
        try:
            await asyncio.wait_for(harness.entered.wait(), timeout=5)
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(pending, timeout=5)
        finally:
            harness.release.set()
            if not pending.done():
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
        cancelled_replay = await client.post("/agent/chat", json=cancelled_payload)
        assert cancelled_replay.status_code == 409
        assert cancelled_replay.json()["error"]["code"] == "INTERRUPTED"
        runs = (await client.get(f"/agent/sessions/{session_id}/runs")).json()["runs"]
        assert [run["status"] for run in runs] == ["succeeded", "failed", "interrupted"]
        history = (await client.get(f"/agent/sessions/{session_id}")).json()
        assert len(history["messages"]) == 2
        assert "private-failed-prompt" not in json.dumps(history)
        assert "private-cancelled-prompt" not in json.dumps(history)
        metrics = (await client.get("/metrics")).text
        assert "auth_failures_total 1.0" in metrics
        assert "active_runs 0.0" in metrics
    assert harness.checked_out == [0, 0, 0]
    assert all(client.is_closed for client in harness.clients)

    # Create real crash remnants. The fresh app must expire only overdue work,
    # retaining a live reservation owned by another instance until its deadline.
    engine = build_async_engine(DatabaseOptions(url=migrated_postgres_url))
    owner = SessionOwner(TENANT_A, CUSTOMER_A, _SUBJECT)
    store = PostgresSessionStore(build_session_factory(engine), run_timeout_seconds=30)
    try:
        expired = await store.begin_run(command(owner))
        live = await store.begin_run(command(owner))
        async with engine.begin() as database:
            await database.execute(
                text(
                    "UPDATE agent_runs SET created_at=now()-interval '2 seconds', "
                    "started_at=now()-interval '2 seconds', "
                    "execution_deadline_at=now()-interval '1 second' WHERE id=:id"
                ),
                {"id": expired.run.run_id},
            )
    finally:
        await engine.dispose()
    restarted = harness.app()
    async with (
        app_lifespan(restarted),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(restarted),
            base_url="http://test",
            headers=harness.headers(),
        ) as client,
    ):
        expired_runs = (await client.get(f"/agent/sessions/{expired.run.session_id}/runs")).json()
        assert expired_runs["runs"][0]["status"] == "interrupted"
        live_runs = (await client.get(f"/agent/sessions/{live.run.session_id}/runs")).json()
        assert live_runs["runs"][0]["status"] == "running"
        busy = await client.post(
            "/agent/chat",
            json={
                "message": "private-busy",
                "session_id": str(live.run.session_id),
            },
        )
        assert busy.status_code == 409 and busy.json()["error"]["code"] == "SESSION_BUSY"
        continued = await client.post(
            "/agent/chat",
            json={
                "message": "new request",
                "session_id": str(expired.run.session_id),
            },
        )
        assert continued.status_code == 200, continued.text
        assert continued.json()["run_id"] != str(expired.run.run_id)
        resumed_input = harness.model_inputs[-1]["input"]
        assert isinstance(resumed_input, list) and len(resumed_input) == 1
    assert harness.checked_out == [0, 0, 0, 0]
    for sentinel in ("private-failed-prompt", "private-cancelled-prompt", "private-injected"):
        assert sentinel not in production_logs.getvalue()
