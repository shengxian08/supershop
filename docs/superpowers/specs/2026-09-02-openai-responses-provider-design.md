# Phase 1.6 OpenAI Responses Provider and Development Runtime Design

- Status: Approved implementation baseline
- Date: 2026-09-02
- Base commit: `fd343cd`
- Target branch: `codex/phase1-3-tool-boundary`

## 1. Purpose

Phase 1.6 replaces the test-only model edge of the verified Phase 1.5 vertical
slice with one real provider adapter while preserving the existing runtime,
tool, business, repository, and HTTP boundaries.

The target development path is:

```text
Uvicorn application factory
    -> validated Settings
    -> FastAPI lifespan
    -> application-owned HTTPX AsyncClient
    -> OpenAIResponsesModelProvider
    -> AgentRuntime
    -> ToolExecutor
    -> GetOrderStatusTool
    -> OrderQueryService
    -> PostgreSQL
    -> Tool Observation
    -> second Responses API request
    -> final HTTP answer
```

The provider adapter uses the OpenAI Responses API directly through HTTPX. It
does not use the OpenAI Python SDK. Tests exercise the actual HTTP adapter with
`httpx.MockTransport`; a paid live OpenAI call is optional and is not part of
the completion gate.

## 2. Binding Architecture Decisions

The following existing boundaries remain unchanged:

- Agent Runtime depends only on the project-owned `ModelProvider` Protocol;
- the OpenAI adapter lives under `infrastructure`;
- Tool Calls remain untrusted and pass through `ToolExecutor`;
- tenant and customer identity remain server-owned;
- Tool adapters do not access SQLAlchemy;
- query repositories return immutable read models;
- PostgreSQL remains the only Phase 1 data infrastructure;
- Agent state remains request-local and in memory;
- no retry, router, fallback, checkpoint, Redis, queue, or worker is introduced.

## 3. Provider-neutral Continuation Contract

The Responses API can return reasoning and other output items that must be sent
back with a later function result when conversation state is managed manually.
The current runtime reconstructs only the normalized Tool Call, so it cannot
faithfully continue such a response.

Phase 1.6 adds the following provider-neutral fields:

```text
ModelContinuation
    format: bounded non-blank identifier
    items: non-empty tuple of deeply immutable strict JSON objects

ModelToolCall
    request: ToolCallRequest
    continuation: ModelContinuation | None = None

AssistantToolCallMessage
    request: ToolCallRequest
    continuation: ModelContinuation | None = None
```

The continuation rules are:

- the Runtime stores it with the Tool Call but never interprets it;
- `ContextBuilder` copies it to the matching assistant Tool Call message;
- it is excluded from duplicate-call fingerprints;
- it never appears in API responses or structured logs;
- `ScriptedModelProvider` remains compatible by using `None`;
- an OpenAI Tool Call must include format `openai.responses.output.v1`;
- OpenAI output items retain their original order;
- the OpenAI adapter rejects unknown formats and call mismatches;
- continuation is released with the request-local `AgentRunState`;
- persistence, encryption at rest, TTL, migration, and checkpoint semantics are
  explicitly deferred.

## 4. OpenAI Request Mapping

The adapter sends exactly one request per `generate()` call to:

```text
POST https://api.openai.com/v1/responses
```

Redirects are disabled, TLS verification remains enabled, and the endpoint is
not configurable in this phase.

The request contains:

```json
{
  "model": "<configured model>",
  "instructions": "<leading system message>",
  "input": [],
  "tools": [],
  "tool_choice": "auto",
  "parallel_tool_calls": false,
  "store": false,
  "include": ["reasoning.encrypted_content"],
  "truncation": "disabled",
  "max_output_tokens": 4096
}
```

Mapping rules:

- at most one System message is accepted, and it must be first;
- User messages become Responses input messages;
- an assistant Tool Call requires a matching OpenAI continuation;
- continuation items are replayed exactly once and in order;
- the adapter does not synthesize a duplicate function call when replaying a
  continuation;
- `ToolResultMessage` becomes `function_call_output` using the exact `call_id`;
- the output is canonical compact JSON for the complete `ToolSuccess` or
  `ToolFailure`, not only the success payload;
- Tool definitions use the flat Responses function shape with `strict=true`;
- this phase supports the current strict object schemas and does not build a
  general JSON Schema compiler;
- unknown Tool names and business argument errors remain the responsibility of
  `ToolExecutor`, not the provider adapter.

## 5. OpenAI Response Classification

The adapter accepts only a completed `response` object and explicitly inspects
the complete ordered `output` array.

Supported output items are:

- reasoning items retained only in continuation;
- completed assistant messages containing `output_text`;
- refusal-only assistant messages;
- one completed custom `function_call`.

Classification rules:

- zero function calls plus ordinary output text becomes `ModelAnswer`;
- zero function calls plus refusal-only content becomes `ModelAnswer`;
- ordinary text mixed with refusal is rejected;
- one function call becomes `ModelToolCall`;
- reasoning and an ordinary assistant preamble may accompany that call and are
  preserved in continuation but are not sent to the HTTP user early;
- refusal plus a function call is rejected;
- more than one function call is rejected defensively even though
  `parallel_tool_calls=false` is requested;
- arguments must decode to a strict JSON object with finite numbers and no
  duplicate object keys;
- unsupported built-in Tool output, malformed content, empty answers, unknown
  output items, failed, queued, in-progress, cancelled, and incomplete responses
  become non-retryable provider failures.

## 6. HTTP, Size, Timeout, and Error Semantics

`openai_max_response_bytes` limits the provider HTTP body before complete
buffering. The adapter uses the streaming response interface, checks a valid
`Content-Length` when available, counts bytes while reading, and stops after at
most `limit + 1` bytes. This transport-level bounded read is not a user-facing
streaming response feature.

The Runtime owns the total `generate()` wall-clock limit through
`agent_model_timeout_seconds`. HTTPX has explicit shorter connect, pool, and
write safeguards; it does not introduce an accidental earlier total read limit.

Error classification is:

| Condition | Retryable |
|---|---:|
| external `CancelledError` | propagate, do not map |
| Runtime total model deadline | `MODEL_TIMEOUT`, true |
| HTTPX timeout/network/protocol failure | true |
| HTTP 408 or 409 | true |
| HTTP 429 rate limit | true |
| HTTP 429 quota/billing exhaustion | false |
| HTTP 5xx | true |
| redirect or deterministic 4xx | false |
| malformed/unsupported/oversized success body | false |

The adapter performs no automatic retry. Errors and logs never contain the API
key, Authorization header, prompt, Tool arguments, response body, or external
error message. Safe provider failure metadata may include only category,
HTTP status, retryability, provider name, and a validated `x-request-id`.

## 7. Configuration and Secrets

`Settings` gains:

| Field | Type | Default |
|---|---|---:|
| `openai_api_key` | `SecretStr | None` | `None` |
| `openai_model` | non-blank bounded `str | None` | `None` |
| `openai_max_output_tokens` | positive integer | `4096` |
| `openai_max_response_bytes` | positive integer | `1048576` |

The corresponding environment variables use the existing
`ECOMMERCE_AGENT_` prefix. Package-level `Settings()` remains valid without
OpenAI values so injected/fake Provider paths stay independent. The configured
OpenAI application factory conditionally requires key and model before any
Engine or HTTP Client is created.

`SecretStr` reduces accidental representation and validation-error disclosure;
it does not encrypt process memory. `.env.example` contains no real key. No key
format prefix is hard-coded because provider key formats can evolve.

## 8. Resource Ownership and Executable Entry

The existing public factory remains:

```text
bootstrap.create_app(settings, model_provider, actor_resolver=None)
```

Its Provider is caller-owned and is never closed by FastAPI.

Phase 1.6 adds:

```text
bootstrap.create_openai_app(settings)
ecommerce_agent.entrypoints.development:create_app
```

The configured factory validates settings synchronously. Its lifespan creates
one SQLAlchemy Engine and one HTTPX AsyncClient, composes the existing graph,
and closes application-owned resources exactly once on normal shutdown,
startup failure, and controlled cancellation. Internal composition is shared;
there is no second object graph, DI container, `owns_provider` flag, or
`ModelProvider.close()` contract.

The development entrypoint is a zero-argument Uvicorn factory. Importing it does
not instantiate Settings, FastAPI, an Engine, a model Provider, or an HTTP
Client. It refuses production mode because the repository does not yet contain
production authentication.

## 9. Health and Productization Boundary

The development MVP also exposes:

- `/health/live`: process/lifespan liveness, no external call;
- `/health/ready`: bounded PostgreSQL connectivity through an injected
  provider-neutral readiness port.

Readiness does not call OpenAI. An upstream provider outage is a request-level
dependency failure, and probing it continuously would consume rate limits and
couple process scheduling to a third-party service.

Alembic CLI resolves the database URL from an explicit Alembic override first
and from the same validated application setting second. The application itself
does not run migrations during startup.

Docker Compose provides PostgreSQL on host port `15433` because the development
machine already uses `5432`. PostgreSQL data uses a named Docker volume rather
than a Windows-specific bind mount. The current Docker Desktop data disk is on
the D drive, so the named volume remains within Docker's D-drive-managed data.

## 10. Verification Boundary

Required evidence includes:

- contract, parser, transport, failure, timeout, cancellation, and lifecycle
  unit tests;
- real `OpenAIResponsesModelProvider` with MockTransport;
- real PostgreSQL Testcontainer for the HTTP -> Agent -> Tool -> Repository ->
  Observation -> second model request -> final answer path;
- liveness and real database readiness tests;
- import and dependency architecture guards;
- Docker build, Compose validation, migration, Uvicorn startup, and health
  checks;
- Ruff, strict Mypy, all tests, migration drift, and `pip check`;
- no required live OpenAI network call or real Secret.

## 11. Explicitly Deferred

- streaming API responses and SSE;
- Provider retry, router, or fallback;
- usage/cost persistence;
- production JWT/OIDC and a production entrypoint;
- persistent conversation state, checkpoint, and resume;
- Redis, Queue, Worker, Execution Ledger, Outbox, and reconciliation;
- refund, cancellation, payment, and other side effects;
- remaining Phase 1 business Tools (`search_products`,
  `get_product_detail`, and `get_order`);
- RAG, Workflow, multiple agents, and Kubernetes.

Completing this design produces a development MVP around the current verified
order-status vertical slice. It does not authorize a claim that the complete
four-Tool Phase 1 business scope or a production-ready platform is finished.
