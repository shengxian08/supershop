"""Loopback Portfolio-only, authenticated trace and executed-source transport."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from time import monotonic
from typing import Annotated, TypedDict, cast
from uuid import UUID

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

from ecommerce_agent.api.error_mapping import authentication_required_response
from ecommerce_agent.api.persistence import session_error_response
from ecommerce_agent.execution.trace import PACKAGE_ROOT, TraceSource
from ecommerce_agent.infrastructure.database.code_trace import TraceJournal
from ecommerce_agent.portfolio.identity import PortfolioActorResolver, PortfolioIdentityService
from ecommerce_agent.security.authentication import AuthenticationError
from ecommerce_agent.sessions.errors import SessionStoreError, SessionStoreErrorCode
from ecommerce_agent.sessions.models import SessionOwner


class SourceReference(TypedDict):
    id: str
    path: str
    start: int
    end: int
    focusStart: int
    focusEnd: int


class SourceFile(TypedDict):
    content: str
    hash: str
    language: str
    lines: int


class SourceDocument(TypedDict):
    reference: SourceReference
    file: SourceFile


def source_document(source: TraceSource) -> SourceDocument:
    prefix = "src/ecommerce_agent/"
    if not source.path.startswith(prefix):
        raise ValueError("SOURCE_UNAVAILABLE")
    path = (PACKAGE_ROOT / source.path[len(prefix) :]).resolve(strict=True)
    if (
        not path.is_relative_to(PACKAGE_ROOT)
        or path.suffix != ".py"
        or path.stat().st_size > 524_288
    ):
        raise ValueError("SOURCE_UNAVAILABLE")
    content = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    digest = hashlib.sha256(content.encode()).hexdigest()
    if digest != source.sha256:
        raise ValueError("TRACE_SOURCE_CHANGED")
    lines = content.split("\n")
    if not 1 <= source.line <= len(lines):
        raise ValueError("SOURCE_UNAVAILABLE")
    return {
        "reference": {
            "id": "live",
            "path": source.path,
            "start": max(1, source.line - 3),
            "end": min(len(lines), source.line + 35),
            "focusStart": source.line,
            "focusEnd": min(len(lines), source.line + 3),
        },
        "file": {"content": content, "hash": digest, "language": "python", "lines": len(lines)},
    }


def install_code_atlas(app: FastAPI, identity: PortfolioIdentityService) -> None:
    router = APIRouter(prefix="/demo/code-atlas", tags=["Local live code trace"])
    resolver = PortfolioActorResolver(identity)

    async def access(request: Request) -> tuple[TraceJournal, SessionOwner]:
        actor = await resolver.resolve(request)
        journal: TraceJournal | None = getattr(request.app.state, "code_atlas_journal", None)
        if journal is None:
            raise SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE)
        return journal, SessionOwner(actor.tenant_id, actor.customer_id, actor.subject or "")

    def failure(request: Request, error: Exception) -> JSONResponse:
        if isinstance(error, AuthenticationError):
            return authentication_required_response(request)
        return session_error_response(
            request,
            error
            if isinstance(error, SessionStoreError)
            else SessionStoreError(SessionStoreErrorCode.STORAGE_UNAVAILABLE),
        )

    @router.get("/requests/{request_id}")
    async def read_trace(
        request: Request, request_id: UUID, after: Annotated[int, Query(ge=0, le=512)] = 0
    ) -> JSONResponse:
        try:
            journal, owner = await access(request)
            page = await journal.read(owner, request_id, after)
        except (AuthenticationError, SessionStoreError, SQLAlchemyError, OSError) as error:
            return failure(request, error)
        return JSONResponse(page, headers={"Cache-Control": "no-store"})

    @router.get("/requests/{request_id}/source/{sequence}")
    async def read_source(request: Request, request_id: UUID, sequence: int) -> JSONResponse:
        try:
            journal, owner = await access(request)
            event = await journal.event(owner, request_id, sequence)
            document = source_document(event.source)
        except (AuthenticationError, SessionStoreError, SQLAlchemyError, OSError) as error:
            return failure(request, error)
        except ValueError as error:
            code = (
                "TRACE_SOURCE_CHANGED"
                if str(error) == "TRACE_SOURCE_CHANGED"
                else "SOURCE_UNAVAILABLE"
            )
            return JSONResponse(
                {"error": {"code": code}}, status_code=409, headers={"Cache-Control": "no-store"}
            )
        return JSONResponse(document, headers={"Cache-Control": "no-store"})

    @router.get("/requests/{request_id}/events", response_model=None)
    async def events(
        request: Request, request_id: UUID, after: Annotated[int, Query(ge=0, le=512)] = 0
    ) -> JSONResponse | StreamingResponse:
        try:
            last_id = request.headers.get("last-event-id")
            recovered = int(last_id) if last_id else 0
            if not 0 <= recovered <= 512:
                raise ValueError
            cursor = max(after, recovered)
        except ValueError:
            return JSONResponse({"error": {"code": "INVALID_CURSOR"}}, status_code=422)
        try:
            journal, owner = await access(request)
            await journal.read(owner, request_id, cursor)
        except (AuthenticationError, SessionStoreError, SQLAlchemyError, OSError) as error:
            return failure(request, error)

        def frame(kind: str, value: object, sequence: int | None = None) -> str:
            prefix = f"id: {sequence}\n" if sequence is not None else ""
            return f"{prefix}event: {kind}\ndata: {json.dumps(value, ensure_ascii=False)}\n\n"

        async def stream() -> AsyncIterator[str]:
            current = cursor
            previous: dict[str, object] | None = None
            deadline = monotonic() + 240
            yield "retry: 1000\n\n"
            while monotonic() < deadline and not await request.is_disconnected():
                try:
                    checked, current_owner = await access(request)
                    page = await checked.read(current_owner, request_id, current)
                except (AuthenticationError, SessionStoreError, SQLAlchemyError, OSError):
                    yield frame("unavailable", {"reason": "ACCESS_OR_STORAGE_UNAVAILABLE"})
                    return
                state = {
                    key: value for key, value in page.items() if key not in {"events", "has_more"}
                }
                if state != previous:
                    yield frame("state", state)
                    previous = state
                items = page["events"]
                assert isinstance(items, list)
                for event in items:
                    current = event["sequence"]
                    yield frame("trace", event, current)
                if (
                    page["status"] != "running"
                    and not items
                    and current >= cast(int, page["last_sequence"])
                    and (
                        page["trace_complete"]
                        or page["recording_error"]
                        or page["truncated"]
                        or page["last_sequence"] == 0
                    )
                ):
                    yield frame("complete", state)
                    return
                if not page["has_more"]:
                    yield ": keepalive\n\n"
                    await asyncio.sleep(0.15)
            yield frame("reconnect", {"after": current})

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Accel-Buffering": "no",
            },
        )

    app.include_router(router)
