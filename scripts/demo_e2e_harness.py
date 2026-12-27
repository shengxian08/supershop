"""Private, bounded stdio controller for real-stack browser tests (never an HTTP API).

Owns one uniquely named disposable PostgreSQL container and four real Demo ASGI
lifespans. Only the model provider is decorated; telemetry uses its real exporter
extension point. No Store, Runtime, tool, registry or repository is replaced.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import os
import re
import socket
import sys
import threading
from collections.abc import Mapping
from contextlib import ExitStack, redirect_stderr, redirect_stdout, suppress
from pathlib import Path
from queue import Empty, Queue
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import uvicorn
from alembic import command
from alembic.config import Config
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client.parser import text_string_to_metric_families
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine
from testcontainers.community.postgres import PostgresContainer

from ecommerce_agent import bootstrap
from ecommerce_agent.agent.models.contracts import (
    AssistantToolCallMessage,
    ModelContinuation,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    ToolResultMessage,
    UserMessage,
)
from ecommerce_agent.core.settings import Settings
from ecommerce_agent.demo import provider as demo_provider
from ecommerce_agent.demo.fixtures import (
    DEMO_CUSTOMER,
    DEMO_OTHER_CUSTOMER,
    DEMO_SUBJECT,
    DEMO_TENANT_A,
    DEMO_TENANT_B,
)
from ecommerce_agent.demo.seed import seed_demo_tenant
from ecommerce_agent.infrastructure.database.models import (
    AgentRunRow,
    AgentSessionRow,
    ConversationTurnRow,
)
from ecommerce_agent.infrastructure.database.session import build_session_factory
from ecommerce_agent.infrastructure.telemetry import OtelTelemetry
from ecommerce_agent.observability.telemetry import SpanName, WorkerEvent

ROOT = Path(__file__).resolve().parents[1]
KEY = "E2E_SYNTHETIC_KEY_91f2"
JWT = "E2E_SYNTHETIC_JWT_a843"
PRIVATE_KEY = "E2E_SYNTHETIC_PRIVATE_KEY_b938"
CONTINUATION = "E2E_SYNTHETIC_CONTINUATION_c417"
PASSWORD = "E2E_SYNTHETIC_DB_PASSWORD_d129"
MAX_IPC = 4096
REAL_PROVIDER = demo_provider.DeterministicDemoProvider


def assert_private_surfaces(
    surfaces: Mapping[str, object],
    forbidden: tuple[str, ...],
) -> None:
    """Check original values and decoded JSON, never an extra escaped serialization.

    JSON log lines may contain JSON strings themselves. The bounded traversal
    follows those layers and rejects raw protocol keys regardless of whitespace;
    the text pattern also detects escaped embedded JSON inside non-JSON bundles.
    """
    raw_fields = {"arguments", "observation", "price_minor", "query"}
    raw_pattern = re.compile(r'\\*"\s*(?:arguments|observation|price_minor|query)\\*"\s*:')
    pending: list[tuple[object, int]] = [(surfaces, 0)]
    visited = 0
    while pending:
        value, depth = pending.pop()
        visited += 1
        assert depth <= 32 and visited <= 100_000, "E2E privacy scan exceeded its bound."
        if isinstance(value, Mapping):
            assert not raw_fields.intersection(value), "E2E privacy payload detected."
            pending.extend((item, depth + 1) for pair in value.items() for item in pair)
        elif isinstance(value, (list, tuple)):
            pending.extend((item, depth + 1) for item in value)
        elif isinstance(value, str):
            assert not any(marker in value for marker in forbidden), "E2E privacy marker detected."
            assert raw_pattern.search(value) is None, "E2E privacy payload detected."
            try:
                decoded = json.loads(value)
            except RecursionError:
                raise AssertionError("E2E privacy scan exceeded its bound.") from None
            except ValueError:
                # Decode each JSONL record before inspecting its event/attribute values.
                lines = value.splitlines()
                if len(lines) > 1:
                    pending.extend((line, depth + 1) for line in lines if line.strip())
            else:
                pending.append((decoded, depth + 1))
        else:
            assert value is None or isinstance(value, (bool, int, float)), (
                "E2E privacy surface has an unsupported value."
            )


class BoundedCapture(io.StringIO):
    def write(self, value: str) -> int:
        if self.tell() + len(value) > 2_000_000:
            raise RuntimeError("E2E capture exceeded its bound.")
        return super().write(value)


class Observer:
    def __init__(self) -> None:
        self.exporters: list[InMemorySpanExporter] = []
        self.telemetries: list[OtelTelemetry] = []
        self.metrics: list[str] = []
        self.calls: list[str] = []
        self.arguments: list[str] = []
        self.observations: list[str] = []
        self.continuations_seen = 0
        self.headers_seen: set[str] = set()
        self.query_release = asyncio.Event()

    def telemetry(self, **_kwargs: Any) -> OtelTelemetry:
        exporter = InMemorySpanExporter()
        telemetry = OtelTelemetry(exporter=exporter, batch_export=False)
        self.exporters.append(exporter)
        self.telemetries.append(telemetry)
        return telemetry


class ObservedProvider:
    def __init__(self, observer: Observer) -> None:
        self.delegate = REAL_PROVIDER()
        self.observer = observer

    async def generate(self, request: ModelRequest) -> ModelResponse:
        # Only the owned browser harness recognizes this synthetic slow scene.
        # It exercises real Runtime cancellation without delaying normal demo calls.
        if any(
            isinstance(message, UserMessage) and message.content == "E2E 慢查询取消验证"
            for message in request.messages
        ):
            await asyncio.sleep(20)
        latest = next(
            (
                index
                for index in range(len(request.messages) - 1, -1, -1)
                if isinstance(request.messages[index], UserMessage)
            ),
            None,
        )
        latest_message = request.messages[latest] if latest is not None else None
        if isinstance(latest_message, UserMessage) and latest_message.content in {
            "E2E 页面关闭后继续查询",
            "E2E 服务重启恢复验证",
        }:
            if latest == len(request.messages) - 1:
                await self.observer.query_release.wait()
            request = request.model_copy(
                update={
                    "messages": tuple(
                        UserMessage(content="搜索耳机。") if index == latest else message
                        for index, message in enumerate(request.messages)
                    )
                }
            )
        for message in request.messages:
            if isinstance(message, ToolResultMessage):
                self.observer.observations.append(message.result.model_dump_json())
            if isinstance(message, AssistantToolCallMessage) and message.continuation:
                assert CONTINUATION in message.continuation.model_dump_json()
                self.observer.continuations_seen += 1
        response = await self.delegate.generate(request)
        if isinstance(response, ModelToolCall):
            self.observer.calls.append(response.request.name)
            self.observer.arguments.append(response.request.model_dump_json())
            return response.model_copy(
                update={
                    "continuation": ModelContinuation(
                        format="e2e.synthetic",
                        items=({"private": CONTINUATION},),
                    )
                }
            )
        return response


class HeaderObserver:
    """Observe headers crossing the socket; delegate the ASGI protocol unchanged."""

    def __init__(self, app: Any, observer: Observer) -> None:
        self.app, self.observer = app, observer

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            values = dict(scope["headers"])
            if values.get(b"authorization") == f"Bearer {JWT}".encode():
                self.observer.headers_seen.add("jwt")
            if values.get(b"x-e2e-private-key") == PRIVATE_KEY.encode():
                self.observer.headers_seen.add("private_key")
        await self.app(scope, receive, send)


class RunningApp:
    def __init__(self, settings: Settings, observer: Observer, port: int = 0) -> None:
        self.instance = str(uuid4())
        self.app = bootstrap.create_demo_app(settings=settings)
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", port))
        self.port = self.socket.getsockname()[1]
        self.server = uvicorn.Server(
            uvicorn.Config(
                HeaderObserver(self.app, observer),
                host="127.0.0.1",
                port=self.port,
                log_config=None,
                access_log=False,
                lifespan="on",
                timeout_graceful_shutdown=10,
            )
        )
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.task = asyncio.create_task(self.server.serve(sockets=[self.socket]))
        async with asyncio.timeout(20):
            while not self.server.started:
                if self.task.done():
                    self.task.result()
                    raise RuntimeError("E2E application startup failed.")
                await asyncio.sleep(0.05)

    async def stop(self) -> None:
        self.server.should_exit = True
        try:
            if self.task is not None:
                await asyncio.wait_for(self.task, 20)
        finally:
            self.socket.close()
        assert not hasattr(self.app.state, "ecommerce_agent_api_dependencies")


class Harness:
    def __init__(self, url: str, logs: BoundedCapture, static_dir: Path) -> None:
        self.url, self.logs = url, logs
        self.static_dir = static_dir
        self.observer = Observer()
        self.apps: dict[str, RunningApp] = {}
        self.engine = create_async_engine(url)
        self.factory = build_session_factory(self.engine)
        self.bindings = ExitStack()

    def settings(self, actor: str) -> Settings:
        values: dict[str, Any] = {
            "environment": "demo",
            "database_url": SecretStr(self.url),
            "demo_static_dir": str(self.static_dir),
            "demo_provider": "deterministic",
            "telemetry_otlp_endpoint": None,
            "openai_api_key": SecretStr(KEY),
            "demo_subject": DEMO_SUBJECT,
            "demo_tenant_id": DEMO_TENANT_A,
            "demo_customer_id": DEMO_CUSTOMER,
        }
        if actor == "tenant":
            values["demo_tenant_id"] = DEMO_TENANT_B
        elif actor == "customer":
            values["demo_customer_id"] = DEMO_OTHER_CUSTOMER
        elif actor == "subject":
            values["demo_subject"] = "demo:other-subject"
        return Settings.model_validate(values)

    async def start(self) -> dict[str, Any]:
        await seed_demo_tenant(self.factory, DEMO_TENANT_A)
        await seed_demo_tenant(self.factory, DEMO_TENANT_B)
        # Temporary binding is confined to this test process, restored on cleanup.
        self.bindings.enter_context(
            patch.object(
                bootstrap,
                "OtelTelemetry",
                self.observer.telemetry,
            )
        )
        self.bindings.enter_context(
            patch.object(
                demo_provider,
                "DeterministicDemoProvider",
                lambda: ObservedProvider(self.observer),
            )
        )
        for actor in ("owner", "tenant", "customer", "subject"):
            app = RunningApp(self.settings(actor), self.observer)
            self.apps[actor] = app
            await app.start()
        return {
            "urls": {actor: f"http://127.0.0.1:{app.port}" for actor, app in self.apps.items()},
            "instance": self.apps["owner"].instance,
        }

    async def restart(self) -> dict[str, Any]:
        old = self.apps["owner"]
        self.observer.metrics.extend(t.render_metrics().decode() for t in self.observer.telemetries)
        await old.stop()
        app = RunningApp(self.settings("owner"), self.observer, old.port)
        self.apps["owner"] = app
        await app.start()
        return {
            "old_instance": old.instance,
            "new_instance": app.instance,
            "old_lifespan_closed": True,
            "old_server_done": bool(old.task and old.task.done()),
            "url": f"http://127.0.0.1:{app.port}",
        }

    async def restart_all(self) -> dict[str, Any]:
        # Every actor-specific HTTP app also owns queue workers. Stop all of
        # them to test loss of the actual claimant, regardless of who won it.
        previous = dict(self.apps)
        await asyncio.gather(*(app.stop() for app in previous.values()))
        for actor, old in previous.items():
            app = RunningApp(self.settings(actor), self.observer, old.port)
            self.apps[actor] = app
            await app.start()
        return {
            "url": f"http://127.0.0.1:{self.apps['owner'].port}",
            "all_workers_stopped": all(app.task and app.task.done() for app in previous.values()),
        }

    async def database(self, session_id: str) -> dict[str, Any]:
        identity = UUID(session_id)
        async with self.factory() as session:
            owner = await session.scalar(
                select(AgentSessionRow).where(
                    AgentSessionRow.tenant_id == DEMO_TENANT_A,
                    AgentSessionRow.id == identity,
                )
            )
            assert owner is not None
            runs = (
                await session.scalars(
                    select(AgentRunRow)
                    .where(
                        AgentRunRow.tenant_id == DEMO_TENANT_A,
                        AgentRunRow.session_id == identity,
                    )
                    .order_by(AgentRunRow.session_version)
                )
            ).all()
            turns = (
                await session.scalars(
                    select(ConversationTurnRow)
                    .where(
                        ConversationTurnRow.tenant_id == DEMO_TENANT_A,
                        ConversationTurnRow.session_id == identity,
                    )
                    .order_by(ConversationTurnRow.sequence_no)
                )
            ).all()
            assert all(CONTINUATION not in t.content for t in turns)
            return {
                "version": owner.version,
                "title": owner.title,
                "runs": [
                    {
                        "id": str(r.id),
                        "trace_id": str(r.trace_id),
                        "status": r.status,
                        "version": r.session_version,
                        "steps": r.model_step_count,
                        "tools": r.tool_call_count,
                    }
                    for r in runs
                ],
                "turns": [
                    {
                        "run_id": str(t.run_id),
                        "role": t.role,
                        "content": t.content,
                        "presentation": t.presentation,
                    }
                    for t in turns
                ],
            }

    def privacy(self) -> dict[str, Any]:
        observer = self.observer
        spans = [span for exporter in observer.exporters for span in exporter.get_finished_spans()]
        attrs = [dict(span.attributes or {}) for span in spans]
        allowed_attrs = {
            "trace_id",
            "run_id",
            "session_id",
            "tool_execution_id",
            "model_step",
            "tool_name",
            "status",
            "failure_category",
            "retryable",
            "http_status",
            "duration_ms",
            "request_trace_id",
        }
        assert spans and all(set(a) <= allowed_attrs for a in attrs)
        for attributes in attrs:
            if "request_trace_id" in attributes:
                value = attributes["request_trace_id"]
                assert isinstance(value, str) and str(UUID(value)) == value
        assert all(span.name in {name.value for name in SpanName} for span in spans)
        run_spans: dict[str, dict[str, int]] = {}
        for span in spans:
            metadata = span.attributes or {}
            if "run_id" in metadata and span.name in {"model.step", "tool.execution"}:
                counts = run_spans.setdefault(str(metadata["run_id"]), {"steps": 0, "tools": 0})
                counts["steps" if span.name == "model.step" else "tools"] += 1
        tools = [span for span in spans if span.name == "tool.execution"]
        assert len(tools) >= 5 and all(
            span.attributes is not None and span.attributes["status"] == "ok" for span in tools
        )
        assert observer.calls[:4] == [
            "search_products",
            "get_product_detail",
            "get_order",
            "get_order_status",
        ]
        assert observer.continuations_seen >= 4
        assert observer.headers_seen == {"jwt", "private_key"}
        key = self.settings("owner").openai_api_key
        assert key is not None and key.get_secret_value() == KEY
        assert PASSWORD in self.url
        assert any('"query":"' in value for value in observer.arguments)
        assert any('"price_minor":' in value for value in observer.observations)
        logs = self.logs.getvalue()
        records = [json.loads(line) for line in logs.splitlines() if line.startswith("{")]
        events = [record["event"] for record in records]
        for event in (
            "demo_mode_started",
            "model_call_completed",
            "tool_execution_completed",
            "agent_chat_completed",
        ):
            assert event in events
        allowed_log_fields = {
            "timestamp",
            "level",
            "logger",
            "event",
            "mode",
            "trace_id",
            "run_id",
            "session_id",
            "model_step",
            "tool_execution_id",
            "tool_name",
            "duration_ms",
            "http_method",
            "http_status",
            "model_steps",
            "tool_calls",
        }
        assert all(set(record) <= allowed_log_fields for record in records)
        metrics = observer.metrics + [t.render_metrics().decode() for t in observer.telemetries]
        labels = []
        samples = []
        for metric in metrics:
            for family in text_string_to_metric_families(metric):
                for sample in family.samples:
                    samples.append(sample)
                    labels.append(sample.labels)
        assert any(s.name == "tool_calls_total" and s.value > 0 for s in samples)
        assert any(s.name == "model_calls_total" and s.value >= 5 for s in samples)
        assert all(set(label) <= {"status", "tool_name", "le", "event"} for label in labels)
        for sample in samples:
            if "event" in sample.labels:
                assert sample.name == "durable_worker_events_total"
                assert set(sample.labels) == {"event"}
                assert sample.labels["event"] in {event.value for event in WorkerEvent}
        assert all(
            label.get("status", "ok") in {"ok", "error", "cancelled", "interrupted"}
            for label in labels
        )
        assert all(
            label.get("tool_name", "unknown")
            in {
                "unknown",
                "search_products",
                "get_product_detail",
                "get_order",
                "get_order_status",
            }
            for label in labels
        )
        bundle = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (ROOT / "frontend" / "dist").rglob("*")
            if path.suffix in {".js", ".html", ".css"}
        )
        surfaces = {
            "bundle": bundle,
            "logs": logs,
            "log_records": records,
            "span_attributes": attrs,
            "metric_labels": labels,
        }
        # Raw JSON protocol markers, not permitted user-facing product facts.
        forbidden = (
            KEY,
            JWT,
            PRIVATE_KEY,
            CONTINUATION,
            PASSWORD,
            self.url,
            '"arguments":',
            '"observation":',
            '"price_minor":',
            '"query":',
        )
        assert_private_surfaces(surfaces, forbidden)
        return {
            "span_count": len(spans),
            "tool_span_count": len(tools),
            "log_event_count": len(records),
            "metric_sample_count": len(samples),
            "continuations_consumed": observer.continuations_seen,
            "raw_arguments_observed": len(observer.arguments),
            "raw_observations_observed": len(observer.observations),
            "headers_observed": sorted(observer.headers_seen),
            "surfaces_checked": list(surfaces),
            "allowlists_checked": True,
            "calls": observer.calls,
            "run_spans": run_spans,
            "sentinels_absent": True,
        }

    async def stop(self) -> None:
        failed = False
        try:
            for app in reversed(list(self.apps.values())):
                try:
                    await app.stop()
                except Exception:
                    failed = True
        finally:
            self.bindings.close()
            await self.engine.dispose()
        if failed:
            raise RuntimeError("E2E application cleanup failed.")


def reply(payload: dict[str, Any]) -> None:
    output = sys.__stdout__
    assert output is not None
    output.write(json.dumps(payload, ensure_ascii=True) + "\n")
    output.flush()


def read_commands(queue: Queue[str]) -> None:
    # A daemon avoids asyncio's executor waiting forever on stdin during cancellation.
    while True:
        line = sys.stdin.readline(MAX_IPC + 1)
        queue.put(line)
        if not line or len(line) > MAX_IPC:
            return


async def next_command(queue: Queue[str]) -> str:
    async with asyncio.timeout(120):
        while True:
            try:
                return queue.get_nowait()
            except Empty:
                await asyncio.sleep(0.05)


async def serve(url: str, logs: BoundedCapture, static_dir: Path) -> None:
    harness = Harness(url, logs, static_dir)
    queue: Queue[str] = Queue(maxsize=1)
    threading.Thread(target=read_commands, args=(queue,), daemon=True).start()
    try:
        reply({"ok": True, "ready": await harness.start()})
        for _ in range(64):
            line = await next_command(queue)
            if not line:
                break
            if len(line) > MAX_IPC:
                raise ValueError("E2E command exceeds its bound.")
            request = json.loads(line)
            operation = request.get("op")
            if operation == "stop" and set(request) == {"op"}:
                break
            if operation == "restart" and set(request) == {"op"}:
                result = await harness.restart()
            elif operation == "restart_all" and set(request) == {"op"}:
                result = await harness.restart_all()
            elif operation == "release_query" and set(request) == {"op"}:
                harness.observer.query_release.set()
                result = {"released": True}
            elif operation == "database" and set(request) == {"op", "session_id"}:
                result = await harness.database(request["session_id"])
            elif operation == "privacy" and set(request) == {"op"}:
                result = harness.privacy()
            else:
                raise ValueError("Invalid E2E command.")
            reply({"ok": True, "result": result})
    finally:
        await harness.stop()


def main(static_dir: Path) -> int:
    logs = BoundedCapture()
    try:
        with redirect_stdout(logs), redirect_stderr(logs):
            os.chdir(ROOT)
            with ExitStack() as owned:
                # DockerClient creation can fail before a container exists. Capture it too.
                container = PostgresContainer(
                    "postgres:16-alpine@sha256:cf78e76683b9ca8c5733cbbdce6c9262b45b6767934dd0a95e671f9a0fc20685",
                    username="e2e_owned",
                    password=PASSWORD,
                    dbname="e2e_owned",
                    driver="asyncpg",
                )
                # Register cleanup immediately after construction, before naming/starting.
                owned.callback(container.stop)
                container.with_name(f"ecommerce-browser-e2e-{uuid4().hex[:12]}")
                # A venv launcher PID can differ from this Python process on Windows.
                # Use a per-invocation token for ownership; the actual PID is diagnostic only.
                owner_token = UUID(os.environ.get("ECOMMERCE_E2E_OWNER_TOKEN", uuid4().hex)).hex
                container.with_kwargs(
                    labels={
                        "ecommerce-agent.e2e.owner-token": owner_token,
                        "ecommerce-agent.e2e.owner-pid": str(os.getpid()),
                    }
                )
                container.start()
                url = container.get_connection_url()
                config = Config(str(ROOT / "alembic.ini"))
                config.set_main_option("sqlalchemy.url", url)
                command.upgrade(config, "head")
                asyncio.run(serve(url, logs, static_dir))
        reply({"ok": True, "stopped": True})
        return 0
    except BaseException:
        # Never transport arbitrary exception/log content through the IPC channel.
        with suppress(Exception):
            reply({"ok": False, "error": "E2E real-stack harness failed."})
        return 1
    finally:
        with redirect_stdout(logs), redirect_stderr(logs), suppress(Exception):
            logging.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--static-dir",
        type=Path,
        default=ROOT / "frontend" / "dist",
        help="Owned static fixture for IPC-only tests; browser E2E always uses frontend/dist.",
    )
    raise SystemExit(main(parser.parse_args().static_dir.resolve()))
