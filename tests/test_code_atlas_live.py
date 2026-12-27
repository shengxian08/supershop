"""Actual Portfolio/Worker/PostgreSQL acceptance against the isolated native cluster."""

import hashlib
import os
import time
from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ecommerce_agent.entrypoints.portfolio_demo import create_app
from ecommerce_agent.execution.trace import source_position
from ecommerce_agent.infrastructure.database.code_trace import TraceJournal
from ecommerce_agent.portfolio.code_atlas import source_document


def test_source_document_reads_exact_loaded_function_and_rejects_other_versions() -> None:
    source = source_position(TraceJournal.append)
    document = source_document(source)
    assert document["file"]["hash"] == source.sha256
    assert "async def append(" in document["file"]["content"].splitlines()[source.line - 1]
    assert hashlib.sha256(document["file"]["content"].encode()).hexdigest() == source.sha256
    with pytest.raises(ValueError, match="TRACE_SOURCE_CHANGED"):
        source_document(source.model_copy(update={"sha256": "0" * 64}))
    with pytest.raises(ValueError, match="SOURCE_UNAVAILABLE"):
        source_document(source.model_copy(update={"path": "../../.env"}))


@pytest.fixture
def actual_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    if os.environ.get("CODE_ATLAS_LIVE_TESTS") != "1":
        pytest.skip("Set CODE_ATLAS_LIVE_TESTS=1 after preparing the isolated native database")
    from scripts.code_atlas_live import configuration, environment

    config = configuration()
    env = environment(config, 8002, 15434)
    for key in list(os.environ):
        if key.startswith("ECOMMERCE_AGENT_") or key == "APP_ENV":
            monkeypatch.delenv(key)
    for key, value in env.items():
        if key.startswith("ECOMMERCE_AGENT_") or key == "APP_ENV":
            monkeypatch.setenv(key, value)
    with TestClient(create_app(), base_url="http://127.0.0.1:8002") as client:
        response = client.post(
            "/demo/login/customer",
            headers={"Origin": "http://127.0.0.1:8002"},
            data={"username": "linxiao", "password": "demo2026"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        yield client


def test_actual_message_records_live_calls_source_and_owned_sse(actual_client: TestClient) -> None:
    client = actual_client
    csrf = client.get("/auth/session").json()["csrf_token"]
    request_id = str(uuid4())
    submitted = client.post(
        "/agent/requests",
        json={"message": "搜索耳机。", "client_request_id": request_id, "task_mode": "shopping"},
        headers={"Origin": "http://127.0.0.1:8002", "X-CSRF-Token": csrf},
    )
    assert submitted.status_code in {200, 202}, submitted.text
    root = f"/demo/code-atlas/requests/{request_id}"
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        state = client.get(f"/agent/requests/{request_id}").json()
        if state["status"] != "running":
            break
        time.sleep(0.1)
    assert state["status"] == "succeeded", state
    page = client.get(root).json()
    events = list(page["events"])
    while page["has_more"]:
        page = client.get(root, params={"after": events[-1]["sequence"]}).json()
        events.extend(page["events"])
    assert not page["recording_error"]
    assert not page["has_more"]
    assert {"api", "sessions", "worker", "runtime", "model", "tools", "business", "db"} <= {
        event["node"] for event in events
    }, client.get(f"/agent/requests/{request_id}/result").json().get("answer")
    assert [event["sequence"] for event in events] == list(range(1, len(events) + 1))
    assert any(event["data"].get("returned_count", 0) > 0 for event in events)
    for event in events:
        if event["phase"] == "enter":
            assert any(
                item["span_id"] == event["span_id"] and item["phase"] == "exit" for item in events
            )
    source = client.get(root + f"/source/{events[0]['sequence']}")
    assert source.status_code == 200
    assert source.json()["file"]["hash"] == events[0]["source"]["sha256"]
    stream = client.get(root + "/events", headers={"Last-Event-ID": "3"})
    assert stream.status_code == 200
    ids = [
        int(line.removeprefix("id: "))
        for line in stream.text.splitlines()
        if line.startswith("id: ")
    ]
    assert ids == list(range(4, len(events) + 1))
    assert "event: complete" in stream.text
    assert "text/event-stream" in stream.headers["content-type"]
    assert client.get(root + "/events", headers={"Last-Event-ID": "-1"}).status_code == 422
    result = client.get(f"/agent/requests/{request_id}/result")
    assert result.status_code == 200
    assert result.json()["answer"]
    client.post(
        "/demo/login/merchant",
        headers={"Origin": "http://127.0.0.1:8002"},
        data={"username": "zhouning", "password": "demo2026"},
        follow_redirects=False,
    )
    assert client.get(root).status_code == 404
    assert client.get(root + "/source/1").status_code == 404
    assert client.get(root + "/events").status_code == 404
    client.cookies.clear()
    assert client.get(root).status_code == 401
