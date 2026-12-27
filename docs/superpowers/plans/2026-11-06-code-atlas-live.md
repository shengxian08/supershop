# Code Atlas Live Implementation Plan

> **For agentic workers:** Execute inline using superpowers:executing-plans, then perform one independent final review.

**Goal:** Send an actual Agent message and visualize real application calls and data summaries with verified source positions.

**Architecture:** Opt-in ContextVar tracing at actual async function boundaries; bounded PostgreSQL event journal scoped to existing runs; Portfolio-only authorized SSE and source routes; a live React workspace sharing the existing graph/source inspector.

**Tech Stack:** Existing Python/FastAPI/SQLAlchemy/PostgreSQL stack, React/TypeScript/Vite, SSE EventSource, pytest and Playwright.

### Task 1: Trace capture and integrity

- [x] Write failing tests for nested call order/parent span, exceptions, no observer, bounded summaries and source integrity.
- [x] Add pure tracing contracts and opt-in decorator under `src/ecommerce_agent/execution/trace.py`.
- [x] Instrument actual HTTP admission, persistent service, claimed Worker, Agent Runtime, model call, ToolExecutor, and selected business/repository functions.

### Task 2: Durable journal and authorized transport

- [x] Add trace model, migration `20261106_0049`, owned/bounded repository and tests.
- [x] Enable trace only in Portfolio composition. Buffer pre-admission events; associate background events with the claimed run.
- [x] Add ownership-checked paginated trace reads, SSE with replay cursor and session checks, and event-bound source reading with hash verification.

### Task 3: Actual Agent environment

- [x] Add a local startup helper using an isolated native PostgreSQL cluster when available; keep random keys and data in ignored `.code-atlas-live/`.
- [x] Migrate and seed synthetic data without touching the original database; run the existing Portfolio app and background workers.

### Task 4: Live workspace

- [x] Add typed trace parsing and a live hook for current login, real request submission, SSE, result fetch, follow/pause and URL recovery.
- [x] Add live message form, event timeline, actual graph highlights, input/output summaries, measured duration, source inspector and real result.
- [x] Keep tutorial mode separate and retain all previous interactions. Add a live-link from existing run inspection if the existing UI supports it cleanly.

### Task 5: Verification and handoff

- [x] Run Python trace/route/ownership tests against real PostgreSQL and existing targeted regressions.
- [x] Run frontend contract tests, typecheck, build, source export checks and real browser live-message acceptance.
- [x] Verify SSE reconnect, no duplicate submission on reload, live events before terminal completion, source match, failure handling and mobile layout.
- [x] Complete independent review, fix material findings, save screenshots and update usage/verification documentation.
