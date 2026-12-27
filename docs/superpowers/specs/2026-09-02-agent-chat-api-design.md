# Phase 1.5 FastAPI Agent Chat Vertical Slice Design

- Status: Implemented and verified
- Date: 2026-09-02
- Base commit: `138127567aa25b951385bdde91b9299605664910`
- Target branch: `codex/phase1-5-agent-chat-api`

## 1. Purpose

Phase 1.5 exposes the already verified provider-neutral Agent Runtime through one
real FastAPI use case without adding a real model vendor, persistent Agent State,
or side-effecting commerce operations.

The required vertical slice is:

```text
POST /agent/chat
    -> HTTP validation
    -> server-owned RequestContext and ActorContext
    -> AgentChatService
    -> AgentRuntime
    -> ModelProvider
    -> ToolExecutor
    -> GetOrderStatusTool
    -> OrderQueryService
    -> SqlAlchemyOrderQueryRepository
    -> PostgreSQL
    -> Tool Observation
    -> AgentRuntime
    -> application result
    -> HTTP response
```

The milestone proves that the current Runtime and Tool boundary can participate in
an application-lifecycle HTTP path. It does not claim that a real LLM, production
authentication, cross-request memory, or a production deployment entrypoint exists.

## 2. Evidence and Constraints From the Current Repository

The design extends, rather than replaces, these verified components:

- `ActorContext` is a frozen, server-owned identity value;
- `AgentRuntime` accepts a `run_id`, user message, and trusted `ToolContext`;
- `ContextBuilder` cannot receive trusted actor identity;
- `ToolExecutor` enforces a server-side Tool whitelist, timeout, validation, safe
  errors, and result-size limits;
- `GetOrderStatusTool` calls `OrderQueryService`, not SQLAlchemy;
- `SqlAlchemyOrderQueryRepository` scopes one query by tenant, customer, and order;
- each repository operation owns a short-lived `AsyncSession`;
- before Phase 1.5, the application did not depend on FastAPI or HTTPX;
- the existing `Settings` boundary has safe package-level defaults and forbids
  unknown fields;
- there is no import-time database connection or model client.

The following existing ADRs remain binding:

- ADR-001: use a modular monolith;
- ADR-002: keep Runtime provider-neutral;
- ADR-003: treat model Tool Calls as untrusted requests;
- ADR-005: use short-lived query sessions;
- ADR-006: use in-memory Phase 1 Agent State;
- ADR-007: PostgreSQL is the only Phase 1 infrastructure service;
- ADR-008: enforce tenant consistency in PostgreSQL.

This increment implements the already documented API-to-Runtime dependency path.
It does not introduce a conflicting architectural decision, so it does not require
a new ADR. A future production authentication mechanism or model-provider lifecycle
decision may require its own ADR when those capabilities are selected.

## 3. Scope

### 3.1 In Scope

- a FastAPI application factory with no import-time resource creation;
- `POST /agent/chat` with strict Pydantic request and response schemas;
- a server-generated trace ID and run ID;
- a server-owned development Actor sourced from validated configuration;
- an API-layer Actor resolver seam for future authentication;
- an HTTP-independent `AgentChatService` use-case boundary;
- application-level result contracts distinct from Runtime and HTTP contracts;
- one composition root for Engine, Repository, Tool, Runtime, and service wiring;
- application lifespan ownership of the SQLAlchemy Async Engine and connection pool;
- safe HTTP mappings for validation, controlled Runtime failures, and unexpected
  failures;
- structured request-completion logging with correlation fields and no message body;
- API unit tests, service unit tests, architecture tests, and a real PostgreSQL
  end-to-end test;
- FastAPI as a runtime dependency and HTTPX as a development/test dependency;
- README updates that describe implemented behavior and remaining limits.

### 3.2 Out of Scope

- OpenAI, Anthropic, or another real model SDK;
- a module-level default `app` that silently selects a fake model;
- Uvicorn process configuration or a production deployment command;
- SSE, streaming responses, or WebSockets;
- client-supplied conversation history or persistent threads;
- Checkpoint, Resume, or cross-request memory;
- Redis, Queue, Worker, Lease, Execution Ledger, Outbox, or Reconciliation;
- retries added by the HTTP layer;
- search, product detail, or general order Tools;
- create, cancel, payment, inventory mutation, or refund operations;
- Workflow, RAG, embeddings, or a vector database;
- JWT, OIDC, sessions, roles, or production authorization policies;
- API Gateway, rate limiting, CORS expansion, OpenTelemetry, metrics, or Kubernetes;
- database schema or Alembic migration changes;
- a generic dependency-injection framework.

## 4. Considered Approaches

### 4.1 Selected: Injected Application Factory With Lifespan Composition

The public construction seam accepts validated settings, an explicit
`ModelProvider`, and an optional explicit API-layer Actor resolver. The composition
root builds concrete application dependencies during FastAPI lifespan startup and
disposes resources during shutdown.

Benefits:

- resource ownership is explicit;
- the API package does not know SQLAlchemy or concrete Tool adapters;
- the Runtime remains HTTP-independent;
- tests inject `ScriptedModelProvider` without model network variability;
- a later real provider can be supplied without changing the route or Runtime;
- the application uses one bounded connection pool instead of one pool per request.

Cost:

- until Phase 1.6 supplies a configured real Provider adapter and process entrypoint,
  callers must construct the ASGI application programmatically;
- `ScriptedModelProvider` is suitable for tests and examples, not as an unbounded
  shared server default.

This cost is accepted because a fake default provider would make the server appear
more complete while weakening the architecture and teaching the wrong boundary.

### 4.2 Rejected: Construct the Full Stack Inside Each Route Call

Creating an Engine, Repository, Runtime, and model client for every HTTP request
would make the route a composition root and would repeatedly create connection
pools. It would also make lifecycle testing and dependency replacement difficult.

### 4.3 Rejected: Add a Real Provider in the Same Increment

A real Provider would introduce secrets, SDK contracts, function-calling wire
formats, network failures, rate limits, and nondeterministic responses at the same
time as the HTTP boundary. Provider integration remains a separate increment after
the HTTP use case is stable.

## 5. Target Dependency Direction

```text
api schemas / middleware / routes
              |
              v
agent application contracts and AgentChatService
              |
              v
AgentRuntime
       |                    |
       v                    v
ModelProvider           ToolExecutor
                            |
                            v
                    GetOrderStatusTool
                            |
                            v
                    OrderQueryService
                            |
                            v
                 OrderQueryRepository port
                            ^
                            |
bootstrap -> SQLAlchemy adapter -> PostgreSQL
```

`bootstrap.py` is the composition root and is the only module in this increment
allowed to import all concrete layers. The API package must not import bootstrap;
bootstrap imports and supplies the API's declared dependencies from the outside.

### 5.1 Forbidden Dependencies

- API route -> AgentRuntime;
- API route -> ToolExecutor or a concrete Tool;
- API -> SQLAlchemy, ORM rows, or a concrete Repository;
- API -> a model SDK;
- Agent application -> FastAPI or Starlette;
- Agent application -> SQLAlchemy, ORM rows, or a concrete Repository;
- Agent Runtime -> API, bootstrap, commerce modules, or infrastructure;
- Tool adapter -> SQLAlchemy Session or ORM rows;
- Query service -> FastAPI `HTTPException`;
- Repository -> HTTP schemas or complete `ActorContext`;
- any module other than bootstrap -> construct the entire concrete dependency graph;
- import-time code -> create an Engine, open a connection, or create a model client.

## 6. Proposed Package Responsibilities

The implementation uses the following responsibility-bearing files. Package marker
files are omitted from the diagram, and these responsibilities must not be merged
across architectural boundaries:

```text
src/ecommerce_agent/
    api/
        app.py
        dependencies.py
        error_mapping.py
        middleware/request_context.py
        routes/agent_chat.py
        schemas/agent_chat.py
    agent/application/
        contracts.py
        service.py
    observability/logging.py
    bootstrap.py
```

### 6.1 Agent Application

`agent.application.contracts` defines a frozen, HTTP-independent `RequestContext`:

```python
@dataclass(frozen=True, slots=True)
class RequestContext:
    trace_id: UUID
    run_id: UUID
    actor: ActorContext
```

Keeping this use-case input next to the application result contracts avoids a
separate generic `core` module whose only consumer would be `AgentChatService`.
These values are server-owned and never come from the request body or model.

`AgentChatService` is the use-case boundary between transport and Runtime. It:

- accepts a trusted `RequestContext` and validated user message;
- creates `ToolContext` from the trusted Actor;
- calls `AgentRuntime.run()` with the server-generated run ID;
- converts `AgentRunSuccess` or `AgentRunFailure` into application contracts;
- does not catch `asyncio.CancelledError` or unexpected programmer errors;
- does not assign HTTP status codes;
- does not query a Repository or interpret an order number.

The application result contracts are frozen and HTTP-independent:

- `AgentChatSuccess`;
- `AgentChatFailure`;
- `AgentChatError`;
- `AgentChatErrorCode`, containing exactly the codes in Section 11.4.

The application contracts deliberately mirror only the Runtime information required
by callers: run ID, answer or safe error, model-step count, and Tool-call count.
This mapping prevents Runtime internals from becoming the public HTTP contract.
The service maps every `AgentRunErrorCode` explicitly and uses no catch-all code
fallback, so adding a Runtime code produces a static or test failure until the
application and HTTP mappings are reviewed.

### 6.2 API

The API layer owns:

- body validation;
- trace and run ID generation;
- Actor resolution;
- RequestContext assembly;
- application-result serialization;
- HTTP status mapping;
- sanitized validation and unexpected-error handlers;
- correlation response headers;
- request-completion logs.

It does not own Agent execution, business authorization, or persistence.

### 6.3 Bootstrap

The composition root builds, in order:

```text
Settings -> DatabaseOptions -> AsyncEngine -> session factory
    -> SqlAlchemyOrderQueryRepository
    -> OrderQueryService
    -> GetOrderStatusTool
    -> ToolRegistry
    -> ToolExecutor
    -> ContextBuilder
    -> AgentRuntime
    -> AgentChatService
    -> API dependencies
```

It supplies an application lifespan to the API factory. The API factory creates
routes and middleware but does not import concrete infrastructure.

## 7. Dependency Injection and Lifecycle

Dependency injection means constructing an object with its dependencies supplied
from outside rather than letting it create globals internally. Without it, routes
would construct Engines, model clients, and services themselves, making replacement
and lifecycle control difficult. In this project, bootstrap performs constructor
injection and FastAPI dependencies expose already-constructed application services
to a request.

FastAPI lifespan is the startup/shutdown boundary for application-owned resources:

```text
startup
  -> build AsyncEngine and connection pool
  -> build the concrete dependency graph
  -> place typed API dependencies on application state
  -> accept requests

shutdown
  -> stop accepting requests
  -> dispose the AsyncEngine
```

`create_app()` first validates bootstrap-required settings synchronously, before it
returns a FastAPI application or creates any external resource. Missing or invalid
bootstrap values raise `BootstrapConfigurationError`, whose public text contains a
stable safe reason but never a configuration value. It then configures project
logging and returns an application whose lifespan closure owns resource creation.
Entering lifespan creates the Engine and concrete graph; leaving lifespan disposes
the Engine. This separates deterministic configuration failure from resource startup
failure. Once the Engine exists, lifespan protects it with `try/finally`, so a later
dependency-construction failure or startup cancellation also disposes the pool.

A connection pool is an application-owned set of reusable database connections.
It avoids a new TCP/database handshake for every query while bounding concurrency.
Without a shared bounded pool, per-request Engine creation would waste connections
and could exhaust PostgreSQL. Phase 1.5 exposes the existing `DatabaseOptions`
policy through the validated settings listed in Section 13; bootstrap maps those
values into one application-owned `DatabaseOptions` instance.

Each Repository call still opens and closes one short-lived `AsyncSession`. The
model call and the next Agent step never hold a Session or transaction.

### 7.1 Ownership Matrix

| Resource | Owner | Created | Closed |
|---|---|---|---|
| AsyncEngine / pool | FastAPI application lifespan | startup | shutdown |
| AsyncSession | Repository method | query entry | query exit |
| AgentRuntime | application lifespan | startup | garbage-collected at shutdown |
| Tool Registry / Executor | application lifespan | startup | no external close |
| injected ModelProvider | caller | before application creation | caller |
| static development Actor resolver | application configuration | `create_app()` | no external close |
| explicit production Actor resolver | caller | before application creation | caller |

The Provider is caller-owned because the current `ModelProvider` Protocol has no
close contract. Phase 1.5 must not guess how a future vendor client is closed. If a
real Provider needs asynchronous lifecycle ownership, Phase 1.6 will add that seam
with vendor evidence.

## 8. Application Construction Contract

The external composition entrypoint in `ecommerce_agent.bootstrap` is:

```python
def create_app(
    *,
    settings: Settings,
    model_provider: ModelProvider,
    actor_resolver: ActorResolver | None = None,
) -> FastAPI
```

Its name, arguments, return type, and these semantics are binding:

- no import-time app, Engine, or Provider creation;
- `model_provider` is always explicit;
- the optional `actor_resolver` argument accepts a hosting application's explicit
  resolver;
- without an explicit resolver, only a non-production static development Actor may
  be built from server configuration;
- production application construction without an explicit Actor resolver fails
  closed;
- missing database or development-Actor configuration fails before serving traffic;
- Alembic migrations are not run automatically at application startup.

Deployments, CI, or tests remain responsible for applying migrations before the app
starts. Automatic application-start migration would create multi-instance races and
hide deployment failures.

## 9. Identity and Authorization Boundary

### 9.1 Selected Phase 1.5 Identity Source

The default non-production Actor comes from server settings:

```text
ECOMMERCE_AGENT_DEVELOPMENT_TENANT_ID
ECOMMERCE_AGENT_DEVELOPMENT_CUSTOMER_ID
```

The request body, query string, and ordinary development headers cannot supply or
override these values.

The body contains only a user message:

```json
{
  "message": "帮我看看订单 10086 到哪了"
}
```

The following body is rejected because `extra="forbid"`:

```json
{
  "message": "帮我看看订单 10086 到哪了",
  "tenant_id": "attacker-selected-tenant",
  "customer_id": "attacker-selected-customer",
  "is_admin": true
}
```

`X-Tenant-ID` and `X-Customer-ID` are not treated as authentication. Moving
caller-controlled identity from a body to a header does not make it trustworthy.

### 9.2 Actor Resolver Seam

An API-layer Actor resolver maps transport authentication state to the domain-neutral
`ActorContext`. Its Protocol belongs to the API boundary because it accepts the HTTP
request:

```python
class ActorResolver(Protocol):
    async def resolve(self, request: Request) -> ActorContext: ...
```

The Phase 1.5 static implementation ignores request identity and returns its
configured Actor. A future JWT/OIDC adapter can validate an Authorization header and
map verified claims to the same `ActorContext` without changing AgentChatService,
Runtime, Tool, or Repository code.

### 9.3 Fail-Closed Production Rule

If `Settings.environment` is production and no explicit Actor resolver is supplied,
application construction fails. It must never silently select the development Actor
in production.

An explicit Actor resolver is a hosting dependency, not evidence that production
JWT/OIDC has been implemented by this repository.

### 9.4 Authorization Semantics

Actor resolution is authentication context creation, not the complete authorization
decision. Order ownership remains enforced in the business query path and SQL filter:

```text
tenant_id AND customer_id AND public order_no
```

A missing, cross-tenant, or cross-customer order remains indistinguishable at the
Tool boundary. The HTTP endpoint does not return an order-specific 403 or 404 that
could reveal resource existence. The Tool provides a safe failure Observation and
the model may produce a normal final answer.

## 10. Request Context and Middleware

Middleware wraps every HTTP request before and after the route. It is needed here to
create correlation data and return the same trace ID on success and handled failure.
Without a middleware boundary, each route would duplicate ID generation and error
responses could lose correlation.

A simplified illustration is:

```python
async def dispatch(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request.state.trace_id = uuid4()
    response = await call_next(request)
    response.headers["X-Trace-ID"] = str(request.state.trace_id)
    return response
```

The production implementation also preserves cancellation and works with the
registered sanitized error handlers; the example only demonstrates the middleware
role.

For every request, middleware:

1. generates a server-owned UUID trace ID;
2. stores it in request state;
3. measures monotonic duration;
4. adds `X-Trace-ID` to handled responses;
5. does not trust or echo an incoming caller-selected trace ID in Phase 1.5.

The sanitized validation and unexpected-error handlers read the same value from
request state and set `X-Trace-ID` themselves. This guarantees correlation even when
framework error-middleware ordering causes a generated error response to bypass the
normal post-route middleware step.

The `/agent/chat` route generates a server-owned run ID before calling the application
service, resolves the Actor, and assembles the frozen RequestContext. This ensures
the run ID is available to logs even if execution raises unexpectedly.

Phase 1.5 UUID trace IDs are correlation identifiers, not OpenTelemetry traces.
W3C `traceparent` support is deferred until distributed tracing is introduced.

## 11. HTTP Contract

### 11.1 Endpoint

```http
POST /agent/chat
Content-Type: application/json
```

No API-version prefix is introduced because the user-approved Phase 1 contract names
the exact route. Versioning is revisited before an externally stable public API.

### 11.2 Request Schema

```json
{
  "message": "帮我看看订单 10086 到哪了"
}
```

Requirements:

- trim leading and trailing whitespace;
- reject blank text;
- allow at most 8,000 Unicode code points;
- reject all unknown fields;
- do not accept run ID, trace ID, actor, Tool arguments, history, or model controls.

This Pydantic limit constrains the parsed message but is not a raw-body streaming
limit. A gateway/ASGI-server body-size limit remains a deployment concern and must
not be falsely claimed by this increment.

### 11.3 Success Response

Status: `200 OK`

```json
{
  "status": "success",
  "run_id": "0af5e760-4ea0-40e5-b8a0-39e6c558a388",
  "answer": "订单 10086 已发货，目前正在运输途中。",
  "model_steps": 2,
  "tool_calls": 1
}
```

The response also contains the `X-Trace-ID` header.

### 11.4 Controlled Agent Failure Response

```json
{
  "status": "error",
  "run_id": "0af5e760-4ea0-40e5-b8a0-39e6c558a388",
  "error": {
    "code": "MODEL_TIMEOUT",
    "message": "Model invocation timed out.",
    "retryable": true
  },
  "model_steps": 1,
  "tool_calls": 0
}
```

HTTP mapping:

| Application error code | HTTP status |
|---|---:|
| `RUN_TIMEOUT` | 504 |
| `MODEL_TIMEOUT` | 504 |
| `MODEL_PROVIDER_FAILED` | 502 |
| `MAX_STEPS_EXCEEDED` | 502 |
| `MAX_TOOL_CALLS_EXCEEDED` | 502 |
| `DUPLICATE_TOOL_CALL_ID` | 502 |
| `DUPLICATE_TOOL_CALL` | 502 |
| `INVALID_MODEL_RESPONSE` | 502 |
| `MODEL_ANSWER_TOO_LARGE` | 502 |

The API does not retry. `retryable` reports Runtime/Provider semantics to a caller;
it is not permission for the route to repeat a potentially expensive request.

### 11.5 Validation Failure

Status: `422 Unprocessable Entity`

The default FastAPI validation body is replaced so raw inputs are not echoed:

```json
{
  "status": "error",
  "error": {
    "code": "INVALID_REQUEST",
    "message": "Request validation failed.",
    "issues": [
      {
        "path": ["body", "message"],
        "code": "string_too_short",
        "message": "Invalid value."
      }
    ]
  }
}
```

Only validation location and machine-readable type are retained. The submitted
message and Pydantic input representation are excluded.

### 11.6 Unexpected Failure

Status: `500 Internal Server Error`

```json
{
  "status": "error",
  "error": {
    "code": "INTERNAL_ERROR",
    "message": "The request could not be completed."
  }
}
```

The client never receives SQL text, database URLs, local paths, Provider details,
exception text, or a stack trace. The server logs a safe error type with correlation
IDs. `asyncio.CancelledError` remains outside ordinary `Exception` handling and must
propagate.

### 11.7 OpenAPI Responses

The route documents explicit success and controlled-error response schemas. Request
validation and internal-error schemas are registered with the app handlers. The
implementation must not annotate every non-200 response as the success model.

## 12. Error Flow

```text
invalid JSON/schema
    -> sanitized 422

Runtime controlled failure
    -> AgentChatFailure
    -> deterministic HTTP map
    -> 502 or 504

Tool validation/rejection/timeout
    -> ToolFailure Observation
    -> next model step
    -> usually final 200 answer

unexpected Runtime/application exception
    -> safe structured server log
    -> sanitized 500

external cancellation/client disconnect
    -> propagate cancellation
    -> no false 500 or success response
```

The API does not convert Tool Observations directly into HTTP errors because Tool
execution is internal to the Agent loop. This preserves the Runtime contract and
prevents transport logic from interpreting commerce Tool details.

## 13. Configuration

`Settings` remains the validated environment boundary. Phase 1.5 adds exactly these
fields and defaults:

| Field | Type and validation | Default |
|---|---|---|
| `database_url` | `SecretStr | None`; when present its revealed value must be a valid SQLAlchemy URL using `postgresql+asyncpg` | `None` |
| `database_pool_size` | positive integer | `5` |
| `database_max_overflow` | non-negative integer | `5` |
| `database_pool_timeout_seconds` | positive finite float | `10.0` |
| `database_pool_recycle_seconds` | positive integer | `1800` |
| `development_tenant_id` | `UUID | None` | `None` |
| `development_customer_id` | `UUID | None` | `None` |
| `agent_max_steps` | positive integer | `8` |
| `agent_max_tool_calls` | non-negative integer | `4` |
| `agent_run_timeout_seconds` | positive finite float | `30.0` |
| `agent_model_timeout_seconds` | positive finite float | `15.0` |
| `agent_max_answer_bytes` | positive integer | `32768` |
| `tool_timeout_seconds` | positive finite float | `5.0` |
| `tool_max_result_bytes` | positive integer | `65536` |

Programmatic construction rejects booleans for numeric fields even though Python
treats `bool` as an `int`. Environment strings are parsed by Pydantic Settings and
then subjected to the same bounds. `Settings` masks the database URL as `SecretStr`
and enables Pydantic's `hide_input_in_errors` behavior. During synchronous bootstrap
validation, `create_app()` reveals the value only to SQLAlchemy's URL parser and
requires the `postgresql+asyncpg` driver. Bootstrap never logs or serializes the
revealed value.

Package-level `Settings()` remains valid without a database URL so configuration
tests and non-HTTP library use do not fail. Before lifespan startup accepts traffic,
bootstrap requires a database URL. When no explicit Actor resolver is supplied,
bootstrap also requires both development Actor UUIDs and rejects that fallback in
production. Missing, malformed, or unsupported bootstrap-required values raise the
typed, sanitized `BootstrapConfigurationError` before any Engine is created.

Secrets and database URLs are never included in logs or HTTP errors. `.env` remains
local and ignored. Phase 1.5 adds a sanitized `.env.example` containing only
non-secret example values needed to run this slice.

## 14. ModelProvider Boundary

The application factory requires an explicit provider-neutral `ModelProvider`.
Phase 1.5 tests use `ScriptedModelProvider` to produce a deterministic sequence:

1. `ModelToolCall(get_order_status)`;
2. `ModelAnswer`.

The integration test inspects the Provider's second recorded request to prove that
the PostgreSQL-derived Tool Observation was returned to the Agent context before the
answer.

`ScriptedModelProvider` is not installed as a module-level or production default. It
has finite scripted state and is not an unbounded concurrent server implementation.

The increment also rejects adding an echo or keyword-based fake Provider. Such a
Provider would embed order intent logic outside the model boundary and make a fake
demo appear to be real Agent behavior.

## 15. Structured Logging and Correlation

The application emits structured records through the standard logging API. Phase
1.5 adds an idempotent JSON formatter/configuration function without a logging vendor
dependency. After bootstrap validation, `create_app()` calls it with the validated
log level during explicit application construction, never at package import. It
configures only the `ecommerce_agent` logger hierarchy. Repeated application
construction must not duplicate handlers installed by this project or remove or
reconfigure caller-owned handlers.

Required events:

- `agent_chat_started`;
- `agent_chat_completed`;
- `agent_chat_failed`.

Required fields when available:

- `trace_id`;
- `run_id`;
- `tenant_id`;
- `customer_id`;
- HTTP method and path;
- HTTP status;
- model-step and Tool-call counts;
- safe error code and error type;
- monotonic duration in milliseconds.

Forbidden log fields:

- complete user message or Prompt;
- full Tool arguments or Observation body;
- database URL;
- access tokens, Provider API keys, or Secrets;
- raw exception message from an untrusted external component.

Runtime logs continue to correlate by `run_id`. Phase 1.5 does not claim distributed
spans, metrics, or end-to-end OpenTelemetry propagation.

## 16. Test Strategy

### 16.1 Settings and Bootstrap Unit Tests

- existing safe defaults remain valid;
- new numeric limits reject booleans, zero, negative, and non-finite values;
- missing database configuration fails application bootstrap clearly;
- malformed URLs and non-`postgresql+asyncpg` drivers fail with a sanitized
  `BootstrapConfigurationError` that omits the submitted value;
- missing development Actor values fail when the static resolver is selected;
- production rejects implicit static development identity;
- an explicit Actor resolver is accepted in production configuration;
- no Engine is created at module import;
- shutdown disposes the application-owned Engine exactly once;
- startup failure after Engine creation also disposes it exactly once.

### 16.2 AgentChatService Unit Tests

- trusted RequestContext run ID reaches Runtime unchanged;
- trusted Actor becomes ToolContext;
- user text reaches Runtime unchanged after API validation;
- Runtime success maps to application success;
- every Runtime error code maps exhaustively to application failure;
- model-step and Tool-call counts are preserved;
- unexpected exceptions propagate;
- cancellation propagates.

The application boundary defines this structural Protocol using the existing Runtime
result union:

```python
class AgentRunner(Protocol):
    async def run(
        self,
        *,
        run_id: UUID,
        user_message: str,
        tool_context: ToolContext,
    ) -> AgentRunResult: ...
```

The concrete `AgentRuntime` satisfies it structurally. Service tests use a recording
fake that implements only this Protocol; the fake must not reproduce Agent-loop
behavior.

### 16.3 API Contract Tests

- success is 200 with the documented schema;
- trace and run IDs are server-generated UUIDs;
- `X-Trace-ID` matches the server trace context;
- sanitized 422 and 500 responses also contain the server `X-Trace-ID`;
- blank and oversized messages return sanitized 422;
- unknown fields return sanitized 422;
- body identity and admin fields cannot be supplied;
- Runtime timeouts return 504;
- other controlled Runtime failures return 502;
- unexpected errors return a sanitized 500;
- validation and error bodies do not echo the message;
- cancellation is not mapped to a false response;
- logs contain correlation fields and omit the message;
- OpenAPI lists the explicit response variants.

### 16.4 PostgreSQL End-to-End Test

The test uses the existing real PostgreSQL Testcontainer and migration fixture:

```text
seed tenant, customer, order, shipment, shipment event
    -> build application with matching static Actor
    -> inject ScriptedModelProvider
    -> POST /agent/chat
    -> Runtime requests get_order_status
    -> Tool uses trusted Actor
    -> Repository reads PostgreSQL
    -> Observation appears in second ModelRequest
    -> scripted final answer becomes HTTP 200
```

Assertions include:

- the exact Tool Call ID is preserved into the Observation;
- the Observation contains the real seeded order/shipment projection;
- the HTTP request cannot override tenant or customer identity;
- a static Actor for another tenant/customer cannot retrieve the order projection;
- application lifespan starts and stops without leaked Engine resources;
- the test does not hold a database Session across the model step.

The application does not run migrations itself; the integration fixture prepares the
database before application lifespan starts.

### 16.5 Architecture Tests

AST-based dependency tests extend the current semantic import guards and cover:

- direct, aliased, relative, package, and wildcard import forms;
- API imports of SQLAlchemy, infrastructure, concrete Repository, concrete Tool, or
  Agent Runtime;
- Agent application imports of FastAPI, Starlette, SQLAlchemy, infrastructure, or a
  concrete Repository;
- Agent Runtime regressions against all existing forbidden roles;
- bootstrap as the narrow explicit composition-root exception;
- import-time Engine or model-client creation where statically detectable.

Tests must reject semantically equivalent import escapes rather than only the exact
import style used by the initial implementation.

## 17. Dependencies

Runtime dependency:

- FastAPI, constrained to a compatible major-version range selected during the
  implementation plan using current official package metadata.

Development/test dependency:

- HTTPX for ASGI request testing.

No model SDK, authentication library, DI framework, retry library, or observability
backend is added. An ASGI process server is deferred until a real configured Provider
entrypoint is designed; tests exercise the FastAPI application directly through ASGI.

## 18. Security Properties

Phase 1.5 must preserve these invariants:

1. identity is never accepted from model output or Tool arguments;
2. the default development identity is never active implicitly in production;
3. Pydantic schemas reject unexpected external fields;
4. validation and internal-error responses do not reflect sensitive input;
5. logs do not contain message, Prompt, Tool payload, database URL, or Secret;
6. the Repository continues tenant/customer ownership filtering in the SQL query;
7. no API code bypasses Tool or application boundaries to read PostgreSQL;
8. no automatic retry duplicates model or Tool work;
9. cancellation is not converted into success or an ordinary business failure;
10. all execution-size and time budgets remain enforced by Runtime and Executor.

## 19. Over-Design Controls

The increment intentionally does not add:

- a generic service locator or DI container;
- a BaseService/BaseRepository hierarchy;
- Unit of Work for read-only queries;
- separate microservices or internal HTTP calls;
- persistent request/run tables;
- a general event bus;
- authentication abstractions beyond the one Actor resolver seam required by the
  route;
- model routing or Provider fallback;
- background tasks;
- a second Runtime implementation;
- automatic database migration on startup.

Every proposed component participates directly in the single HTTP vertical slice or
protects an existing security/lifecycle boundary.

## 20. Acceptance Criteria

Phase 1.5 is complete only when current-head evidence proves all of the following:

1. `POST /agent/chat` accepts only the strict message schema;
2. trace ID, run ID, tenant ID, and customer ID are server-owned;
3. AgentChatService, not the route, calls AgentRuntime;
4. AgentRuntime remains independent of FastAPI and commerce persistence;
5. the real path reaches ToolExecutor, GetOrderStatusTool, OrderQueryService, and a
   real PostgreSQL Repository;
6. the PostgreSQL-derived Observation is present in the next ModelRequest;
7. success, validation, controlled failure, unexpected failure, and cancellation
   paths match this specification;
8. application lifespan owns and disposes the Async Engine;
9. database Sessions remain short-lived and are not held while waiting for a model;
10. architecture tests enforce dependency direction and trusted-context isolation;
11. logs contain safe correlation fields and no message or Secret;
12. no database migration is added and migration-drift verification remains clean;
13. focused unit/API/integration tests pass;
14. the full test suite, Ruff, strict Mypy, and `pip check` pass;
15. README describes the HTTP vertical slice and explicitly says that a real
    Provider, production authentication, persistent State, and a default production
    process entrypoint do not yet exist;
16. the branch receives a final architecture/code review with all blocking findings
    closed.

## 21. Next Increment Boundary

After Phase 1.5 acceptance and a new Phase Gate Review, the next candidate is Phase
1.6: one real Provider adapter and an executable application entrypoint. That phase
must separately decide Provider SDK ownership, secret loading, function-calling wire
mapping, rate-limit behavior, network retries, and optional live smoke-test policy.

Phase 1.5 must not pre-implement those decisions.
