# Phase 1.3 Tool Boundary Design

- Status: Accepted
- Date: 2026-08-31
- Scope: one read-only `get_order_status` Tool plus reusable Tool contracts, Registry, and Executor

## 1. Context

Phase 1.2 has a tested application use case and PostgreSQL adapter:

```text
ActorContext
    ↓
OrderQueryService
    ↓
OrderQueryRepository
    ↓
PostgreSQL
```

The next boundary must allow a future Agent Runtime to request this use case without giving the model authority to choose Python callables, supply trusted identity, bypass validation, or observe internal exceptions.

ADR-003 already establishes the invariant: a model Tool Call is an untrusted request, not authorization.

## 2. Goals

Phase 1.3 will provide:

- a JSON-compatible `ToolCallRequest` carrying `tool_call_id`, tool name, and raw arguments;
- a server-owned `ToolContext` carrying `ActorContext`;
- immutable Tool definition, success, and failure contracts;
- an instance-scoped Tool Registry with duplicate-name rejection and no import-time registration;
- a Tool Executor that enforces the whitelist, timeout, result-size limit, and safe error mapping;
- a `get_order_status` Tool Adapter that validates only `order_no`, calls `OrderQueryService`, and serializes an explicit output Schema;
- deterministic unit tests using the existing query-service fake.

## 3. Non-goals

This phase will not add:

- an Agent Loop or Agent State;
- a ModelProvider or any OpenAI/Anthropic SDK;
- FastAPI or `/agent/chat`;
- tool retries, parallel calls, checkpointing, or resume;
- Redis, queue, worker, lease, outbox, or execution ledger;
- cancellation/refund or any side-effecting Tool;
- role-based policy, human confirmation, or production authentication;
- dynamic plugin discovery, entry points, decorators, or MCP;
- persistence for Tool Calls or audit events.

Timeout and bounded result size are execution guards, not retries or durable execution.

## 4. Alternatives Considered

### 4.1 Framework-native Tools

LangChain or LangGraph could generate Tool Schemas and dispatch calls quickly. This was rejected for Phase 1.3 because the project is intentionally learning and stabilizing its own trust boundary before comparing it with a framework. A framework adapter can be added after the internal contract is stable.

### 4.2 Decorators and a global Registry

A decorator such as `@tool("get_order_status")` could register functions during import. This was rejected because import order would mutate global state, duplicate-name behavior would be harder to isolate, and tests would need to reset a singleton.

### 4.3 Explicit Tool objects, Registry, and Executor

This is the selected approach. Concrete Tool objects are constructed with their application-service dependencies and passed to an instance-scoped Registry. The Executor depends only on generic Tool contracts and the Registry. The extra objects make ownership and tests explicit without introducing a framework.

## 5. Module Structure

```text
src/ecommerce_agent/tools/
    __init__.py
    contracts.py
    errors.py
    registry.py
    executor.py
    schemas/
        __init__.py
        order_status.py
    adapters/
        __init__.py
        get_order_status.py

tests/tools/
    test_registry.py
    test_executor.py
    adapters/
        test_get_order_status.py
```

Responsibilities:

- `contracts.py`: generic types shared by Runtime, Registry, Executor, and adapters;
- `errors.py`: duplicate-registration and generic, sanitized Tool-rejection exceptions; public execution failures remain data contracts;
- `registry.py`: whitelist lookup and definition listing, never invocation;
- `executor.py`: execution control and error mapping, never business logic;
- `schemas/order_status.py`: strict Pydantic arguments and output shapes for one Tool;
- `adapters/get_order_status.py`: translation between Tool contracts and `OrderQueryService`;
- tests mirror these boundaries.

The existing ordering Application and Domain modules must not import `ecommerce_agent.tools`.

## 6. Contracts

### 6.1 JSON values

Tool arguments and serialized outputs use Pydantic's recursive `JsonValue` type. Generic contracts will not use unconstrained `Any`.

### 6.2 ToolCallRequest

`ToolCallRequest` is an immutable Pydantic model with:

- `tool_call_id: str`, non-empty and bounded;
- `name: str`, non-empty and bounded;
- `arguments: dict[str, JsonValue]`;
- `extra="forbid"`.

Parsing a provider-specific JSON argument string remains the future ModelProvider adapter's responsibility. The internal Executor receives an already JSON-decoded mapping.

### 6.3 ToolContext

`ToolContext` is a frozen, slotted dataclass containing only:

```python
actor: ActorContext
```

It is created by trusted server composition. The model cannot submit or override it.

Trace IDs are intentionally deferred until the observability/request-context increment. They will be added to this server-owned context, never to Tool arguments.

### 6.4 ToolDefinition

`ToolDefinition` is an immutable contract containing:

- stable snake-case `name`;
- concise `description` for the model;
- Pydantic-generated JSON input Schema.

`get_order_status` exposes exactly one input property: `order_no`.

### 6.5 ExecutableTool Protocol

The generic protocol exposes:

```python
definition -> ToolDefinition
invoke(*, context: ToolContext, arguments: Mapping[str, JsonValue]) -> BaseModel
```

Each concrete adapter owns one line of Pydantic validation because the Protocol must store heterogeneous tools without erasing type safety through `Any`. Validation failures propagate as `pydantic.ValidationError` to the Executor, which maps them uniformly.

### 6.6 Execution results

Execution returns a discriminated union:

```text
ToolSuccess
    status = "success"
    tool_call_id
    tool_name
    output: JsonValue

ToolFailure
    status = "error"
    tool_call_id
    tool_name
    error:
        code
        message
        retryable
        issues (only for validation failures)
```

The result keeps the original `tool_call_id` so a future Agent State can append the correct Observation.

## 7. `get_order_status` Schemas

### 7.1 Arguments

`GetOrderStatusArguments`:

- only `order_no` is accepted;
- leading/trailing whitespace is stripped;
- the result must contain 1–64 characters;
- extra fields are forbidden.

Therefore this model-generated request is rejected:

```json
{
  "order_no": "10086",
  "tenant_id": "attacker-selected-tenant",
  "customer_id": "attacker-selected-customer"
}
```

### 7.2 Output

`GetOrderStatusOutput` mirrors the public read projection through Pydantic models:

- order number;
- order status;
- optional shipment;
- optional latest shipment event;
- timezone-aware datetimes serialized in JSON mode.

The Tool does not return an ORM Row, Domain dataclass, exception, or SQLAlchemy object. Mapping is explicit so future API/model contracts can evolve independently of database rows.

## 8. Registry Design

`ToolRegistry` is constructed from an iterable of `ExecutableTool` instances.

It provides:

- `get(name) -> ExecutableTool | None`;
- `definitions() -> tuple[ToolDefinition, ...]` in deterministic name order.

Construction fails with `DuplicateToolRegistrationError` if two tools use the same name. Silent replacement is forbidden because it could redirect a trusted name to the wrong implementation.

The Registry does not:

- validate arguments;
- invoke tools;
- catch exceptions;
- create services or database connections;
- mutate after construction.

## 9. Executor Design

`ToolExecutor` receives through dependency injection:

- `ToolRegistry`;
- one positive per-call timeout;
- one positive maximum serialized-result byte size.

Execution order:

```text
ToolCallRequest
      ↓
Registry exact-name lookup
      ↓ unknown
UNKNOWN_TOOL

known
      ↓
asyncio timeout boundary
      ↓
concrete Tool Pydantic validation
      ↓ invalid
INVALID_TOOL_ARGUMENTS

valid
      ↓
Tool Adapter → Application Service
      ↓ OrderNotFoundError
ORDER_NOT_FOUND

success
      ↓
Pydantic output → JSON-compatible value
      ↓
UTF-8 serialized-size check
      ↓ too large
TOOL_RESULT_TOO_LARGE

within limit
      ↓
ToolSuccess
```

Timeout maps to `TOOL_TIMEOUT` with `retryable=false`; Phase 1.3 does not automatically retry. A timeout is not proof that a future side-effecting Tool did nothing. Risk-aware retry and `UNKNOWN` handling belong to the later Execution Ledger design.

An unexpected exception is logged with `logger.error` using only the event name, Tool name, Tool Call ID, and exception class. It does not attach `exc_info`, raw arguments, or the exception message. The Executor maps it to `TOOL_EXECUTION_FAILED` with a fixed public message.

The Executor is the only allowed broad exception boundary. Concrete Tool adapters catch only known Domain/Application exceptions and translate them into a generic `ToolRejectedError(code, message, retryable)` defined by the Tool layer. For example, `get_order_status` catches `OrderNotFoundError` and raises a sanitized Tool rejection. The generic Executor therefore does not import the ordering module but still owns the one public result format.

## 10. Error Taxonomy

| Code | Public message | Retryable | Source |
|---|---|---:|---|
| `UNKNOWN_TOOL` | Requested tool is not available. | false | Registry miss |
| `INVALID_TOOL_ARGUMENTS` | Tool arguments are invalid. | false | Pydantic validation |
| `ORDER_NOT_FOUND` | Order was not found. | false | Application error translated by Tool Adapter |
| `TOOL_TIMEOUT` | Tool execution timed out. | false | Executor timeout; outcome is not assumed safe to retry |
| `TOOL_RESULT_TOO_LARGE` | Tool result exceeded the allowed size. | false | Executor result guard |
| `TOOL_EXECUTION_FAILED` | Tool execution failed. | false | Unexpected internal error |

Validation issues expose only field path, stable Pydantic error type, and a safe message. They must omit the rejected raw input value.

Unknown, missing, and unauthorized resources do not reveal internal implementation details. PostgreSQL and SQLAlchemy exception text must never enter a Tool result.

## 11. Security Properties

The phase is accepted only if tests prove:

1. `get_order_status` input Schema contains `order_no` and not `tenant_id` or `customer_id`;
2. extra identity fields are rejected before the query service is called;
3. `ActorContext` comes from `ToolContext` and reaches `OrderQueryService` unchanged;
4. Registry dispatch uses exact whitelist names;
5. duplicate Tool names fail at composition time;
6. errors never include raw arguments, database details, or stack traces;
7. the concrete Tool Adapter has no SQLAlchemy/infrastructure import;
8. ordering Application/Domain code has no Tool-layer import.

Prompt instructions are not counted as security controls.

## 12. Testing Strategy

### 12.1 Registry unit tests

- known name resolves to the exact object;
- unknown name returns no object;
- definitions are deterministic;
- duplicate names raise a specific configuration error.

### 12.2 Tool Adapter unit tests

- valid `order_no` plus server-owned actor returns exact typed output;
- whitespace is normalized;
- missing/blank/oversized order numbers fail Pydantic validation;
- extra tenant/customer fields fail before repository invocation;
- order with no shipment serializes `shipment=null`;
- Adapter structurally satisfies `ExecutableTool`;
- Adapter imports no SQLAlchemy module.

Tests use `OrderQueryService` plus `FakeOrderQueryRepository`, not a mock of the service, so the real authorization parameter flow remains visible.

### 12.3 Executor unit tests

- success preserves `tool_call_id` and produces JSON-compatible output;
- unknown Tool maps safely;
- validation errors map to safe field issues without raw inputs;
- a Tool Adapter's sanitized `ToolRejectedError` maps to the existing public contract;
- timeout maps without automatic retry;
- unexpected errors are logged and sanitized;
- oversized serialized output is rejected;
- a failed call does not mutate the Registry.

No PostgreSQL Integration Test is added for this phase because Phase 1.2 already verifies Service → SQLAlchemy Adapter → PostgreSQL. Tool tests exercise a new boundary with the real application service and test fake. A future API E2E test will compose all layers.

## 13. Observability Boundary

Phase 1.3 uses structured standard-library logging only for unexpected execution failures. It records:

- event name;
- tool name;
- tool call ID;
- error class.

It does not record:

- raw arguments;
- complete exception messages from database/provider code;
- customer or tenant identifiers;
- order details.

Trace and request IDs will be added when the server-owned request context exists. This avoids inventing model-supplied correlation IDs.

## 14. Over-design Review

The following are intentionally excluded despite being common in larger Tool platforms:

- generic dependency-injection container;
- decorators and automatic module scanning;
- tool version negotiation;
- dynamic policy engine;
- JSON Schema implementation written by hand;
- automatic retry/backoff;
- distributed timeout or cancellation propagation;
- Tool persistence/audit tables;
- MCP conversion;
- generic typed Tool base class with complex variance machinery.

The selected design has one Protocol, one immutable Registry, one Executor, one concrete Adapter, and strict Pydantic request/output models. Each solves a requirement already present in ADR-003 or the approved Phase 1 scope.

## 15. Acceptance Boundary

After Phase 1.3, the project may claim:

- one application use case is exposed through a provider-neutral, server-whitelisted Tool boundary;
- model-selected identity fields are rejected;
- Tool invocation has validation, timeout, bounded output, safe errors, and deterministic tests.

It still may not claim:

- a functioning Agent Loop;
- real model Function Calling;
- persistent Agent State or Observations;
- reliable side-effect execution;
- production authentication, authorization roles, or audit persistence.

## 16. Next Increment

After this design is implemented and reviewed, Phase 1.4 will define `ModelProvider`, scripted model responses, Agent State, and a bounded single-request Agent Loop that consumes `ToolDefinition`, emits `ToolCallRequest`, invokes `ToolExecutor`, and attaches results by `tool_call_id`.
