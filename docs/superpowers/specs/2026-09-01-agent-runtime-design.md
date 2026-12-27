# Phase 1.4 Provider-neutral Agent Runtime Design

- Status: Approved for planning
- Date: 2026-09-01
- Scope: an offline, deterministic, bounded single-request Agent Loop over the
  existing Phase 1.3 Tool boundary

## 1. Context

Phase 1.3 provides a tested Tool trust boundary:

```text
ToolCallRequest (untrusted)
    ↓
ToolExecutor
    ↓
ToolRegistry whitelist
    ↓
Tool Adapter
    ↓
Application Query Service
```

The project still has no component that asks a model for a decision, dispatches
the resulting Tool Call, records the Observation, and asks the model for a final
answer. Phase 1.4 adds that control loop without adding an HTTP API, a real model
SDK, persistent state, or side-effect reliability.

The design is constrained by existing decisions:

- ADR-002 requires a provider-neutral Runtime and a scripted test provider;
- ADR-003 treats every model Tool Call as an untrusted request;
- ADR-006 keeps Phase 1 Agent State in memory for one request only;
- the approved Phase 1 scope requires model and request timeouts, separate step
  and Tool-call budgets, Observation feedback, duplicate read-only Tool Call
  detection, cancellation propagation, and standard errors.

## 2. Goals

Phase 1.4 will provide:

- a small `ModelProvider` Protocol with project-owned request and response
  contracts;
- a deterministic `ScriptedModelProvider` that requires no API key or network;
- typed provider-neutral model messages and Tool definitions;
- an in-memory `AgentRunState` with explicit invariants;
- a `ContextBuilder` that projects State into a `ModelRequest`;
- a bounded single-request `AgentRuntime`;
- request-level and model-call timeouts while preserving the existing Tool
  timeout;
- separate maximum model-step and Tool-call limits;
- exact `tool_call_id` correlation between a model request and its Observation;
- duplicate Tool Call ID and duplicate canonical read-only Tool Call detection;
- safe, stable Runtime result and error contracts;
- deterministic happy-path, error-path, cancellation, and architecture tests.

The completed increment must prove this offline chain:

```text
User message
    ↓
AgentRunState
    ↓
ContextBuilder
    ↓
ScriptedModelProvider → ModelToolCall
    ↓
ToolExecutor
    ↓
ToolSuccess | ToolFailure
    ↓
AgentRunState Observation
    ↓
ContextBuilder
    ↓
ScriptedModelProvider → ModelAnswer
    ↓
AgentRunSuccess
```

## 3. Non-goals

Phase 1.4 will not add:

- FastAPI, `/agent/chat`, or `AgentChatService`;
- OpenAI, Anthropic, or another real model SDK;
- streaming model responses;
- model routing, fallback, retry, or token accounting;
- multiple Tool Calls in one model response;
- parallel Tool scheduling or a generic scheduler;
- persistent Thread, Message, Run, Step, or Tool Invocation records;
- Checkpoint, Resume, cross-request Memory, or conversation history;
- Workflow, graph nodes, human approval, or LangGraph;
- RAG, embeddings, vector storage, or retrieval;
- Redis, Queue, Worker, Lease, Outbox, Execution Ledger, or Reconciliation;
- cancellation/refund or another side-effecting Tool;
- prompt tokenization or tokenizer-specific context budgeting;
- a dependency-injection framework or dynamic component discovery.

The Runtime is bounded and testable, but it is not yet durable or recoverable.

## 4. Alternatives Considered

### 4.1 Store generic chat messages as the Runtime State

The smallest implementation could maintain a `list[ChatMessage]` containing
`system`, `user`, `assistant`, and `tool` roles and pass it directly to the
provider.

This was rejected because a transport-shaped message list does not explicitly
model Runtime invariants. Tool Call uniqueness, Observation correlation,
terminal state, counters, Replay, and later Checkpoint concerns would have to be
reconstructed from generic messages. The shared message type would also tend to
grow into the union of provider-specific SDK fields.

### 4.2 Implement a generic Workflow or graph engine now

The loop could be represented as `BUILD_CONTEXT`, `INVOKE_MODEL`,
`DISPATCH_TOOL`, `APPEND_OBSERVATION`, and `FINISH` nodes with generic edges and
guards.

This was rejected because Phase 1.4 has one small loop and no pause, resume,
human approval, or branching business workflow. A generic graph abstraction
would introduce node, edge, transition, command, and serialization contracts
without evidence that the direct loop is insufficient.

### 4.3 Typed run transcript plus Context projection

This is the selected approach. The Runtime owns a typed execution transcript and
explicit counters. The Context Builder projects that State into provider-neutral
model messages. The provider sees only `ModelRequest`; it does not receive a
mutable `AgentRunState`. This preserves provider isolation while keeping the
control flow direct and reviewable.

## 5. Module Structure

```text
src/ecommerce_agent/
    agent/
        __init__.py
        models/
            __init__.py
            contracts.py
            errors.py
            scripted.py
        runtime/
            __init__.py
            contracts.py
            context.py
            errors.py
            state.py
            runtime.py
    tools/
        executor.py          # additive definitions() facade only

tests/
    agent/
        __init__.py
        models/
            __init__.py
            test_contracts.py
            test_scripted.py
        runtime/
            __init__.py
            test_architecture.py
            test_context.py
            test_runtime.py
            test_state.py
```

Responsibilities:

- `agent.models.contracts` owns provider-neutral messages, requests, responses,
  and the `ModelProvider` Protocol;
- `agent.models.errors` owns sanitized expected provider-boundary exceptions;
- `agent.models.scripted` owns the offline deterministic provider;
- `agent.runtime.contracts` owns Runtime options, public success/failure
  results, and public safe error values;
- `agent.runtime.state` owns one request's mutable aggregate and its invariants;
- `agent.runtime.context` owns the pure State-to-`ModelRequest` projection;
- `agent.runtime.errors` owns internal state-transition exceptions that indicate
  programmer or model-protocol violations;
- `agent.runtime.runtime` owns the bounded control loop and error mapping;
- `tools.executor` remains the single Runtime-facing Tool capability and gains
  only a read-only definition snapshot method.

Files may be combined during planning if the exact implementation remains small,
but responsibilities and dependency directions must remain distinct. Empty
placeholder modules are not acceptance evidence.

## 6. Provider-neutral Model Contracts

### 6.1 Immutability and validation

All public model contracts are frozen Pydantic v2 models with
`extra="forbid"`. They must not expose mutable nested containers. Existing
`ToolDefinition`, `ToolCallRequest`, and `ToolExecutionResult` values are reused;
the Runtime must not define parallel Tool contract types.

Text fields reject empty or whitespace-only content. Public length and byte
limits are enforced by explicit fields or Runtime options rather than relying on
a future provider.

### 6.2 Messages

The internal message union contains these discriminated variants:

```text
SystemMessage
    type = "system"
    content: str

UserMessage
    type = "user"
    content: str

AssistantToolCallMessage
    type = "assistant_tool_call"
    request: ToolCallRequest

ToolResultMessage
    type = "tool_result"
    result: ToolSuccess | ToolFailure
```

There is no provider-specific role enum, response ID, stop reason, cache field,
or raw SDK payload. A future provider Adapter maps these variants to its own
wire format.

The final assistant answer is a Runtime result, not a message used for another
model step in Phase 1.4. It therefore does not need a separate history-message
variant yet.

### 6.3 ModelRequest

`ModelRequest` contains:

```text
messages: tuple[ModelMessage, ...]
tools: tuple[ToolDefinition, ...]
```

Both tuples are immutable snapshots. Tool definitions are sorted by the existing
`ToolRegistry`; the Context Builder preserves that order. The request contains no
`ActorContext`, tenant ID, customer ID, SQLAlchemy object, application service,
or Tool callable.

### 6.4 ModelResponse

Phase 1.4 accepts exactly two discriminated response variants:

```text
ModelAnswer
    type = "answer"
    content: str

ModelToolCall
    type = "tool_call"
    request: ToolCallRequest
```

`ModelResponse` is the union of these two variants. A model Tool Call is still
untrusted: constructing a `ModelToolCall` validates its structural shape, but
authorization and executable-name validation remain server responsibilities.

Provider argument strings are not part of the internal contract. A future real
provider Adapter must parse its wire-level arguments, validate
`ToolCallRequest`, and either return `ModelToolCall` or raise a sanitized
`ModelProviderError`.

### 6.5 ModelProvider Protocol

The public capability is intentionally small:

```text
ModelProvider.generate(request: ModelRequest) -> ModelResponse
```

`generate` is asynchronous. Runtime code depends on this Protocol, never on a
concrete provider or SDK.

Generation settings such as provider model name and temperature belong to a
future concrete Adapter's configuration. Token usage and provider request IDs
will be added through an observability design when a real provider supplies
evidence for the common representation.

## 7. Provider Error Boundary

`ModelProviderError` is an expected sanitized exception raised at the internal
provider boundary. It carries only:

```text
retryable: bool
```

`retryable` must be an exact built-in `bool`; construction rejects coercible or
truthy values so an invalid provider Adapter cannot leak a later validation
error through the Runtime boundary.

Its message is fixed and safe. Provider SDK exception text, response bodies,
prompts, user messages, and credentials are never placed in the exception's
public representation.

The Runtime maps expected and unexpected provider exceptions as follows:

- `ModelProviderError` → `MODEL_PROVIDER_FAILED`, preserving only `retryable`;
- an unexpected `Exception` from `generate` → safe
  `MODEL_PROVIDER_FAILED`, `retryable=false`, plus an error log containing only
  safe metadata and the exception class name;
- `asyncio.CancelledError` is never caught as a provider failure;
- expiration of the model timeout → `MODEL_TIMEOUT`, `retryable=true`.

The provider Protocol does not perform automatic retry. Retry policy requires a
real provider's failure taxonomy and is outside Phase 1.4.

## 8. ScriptedModelProvider

`ScriptedModelProvider` is a deterministic Adapter, not a keyword planner and
not a fake LLM implementation.

At construction it receives an immutable sequence of validated
`ModelResponse` values. Each `generate` call:

1. stores the immutable `ModelRequest` snapshot it received;
2. returns the next scripted response;
3. advances exactly once.

It exposes prior requests as a tuple for tests and demonstrations. Callers cannot
mutate the remaining script or recorded requests.

Calling `generate` after the script is exhausted raises
`ScriptedModelExhaustedError`, a non-retryable `ModelProviderError`. Timeouts and
unexpected failures use dedicated test providers in Runtime tests instead of
adding sleep/raise commands to the production scripted provider.

## 9. AgentRunState

### 9.1 Purpose

`AgentRunState` is the authoritative in-memory aggregate for one Runtime call.
It is not a database entity, provider message list, prompt, conversation Memory,
or Checkpoint.

The state holds:

```text
run_id: UUID
user_message: str
model_steps: int
tool_calls: int
transcript: ordered ModelToolCall and ToolExecutionResult entries
final_answer: ModelAnswer | None
seen_tool_call_ids: private set[str]
seen_tool_fingerprints: private set[str]
```

The aggregate may be internally mutable so a loop does not copy its complete
history on every step. It exposes immutable tuples and read-only properties.
Transcript entries remain frozen validated contracts.

### 9.2 Invariants

State methods enforce:

1. one immutable `run_id` and original user message per Run;
2. every accepted `tool_call_id` is unique within the Run;
3. an Observation can be recorded only after its matching Tool Call;
4. an accepted Tool Call receives at most one Observation;
5. a Tool result's `tool_name` matches the associated request name;
6. one final answer can be recorded;
7. no model step, Tool Call, Observation, or answer can be added after the Run
   reaches a terminal state;
8. counters cannot be changed directly by consumers;
9. a rejected duplicate or over-budget Tool Call is not counted as executed;
10. external code cannot mutate transcript or duplicate-detection state.

An incomplete Tool Call without an Observation may exist only while its
execution is in progress or after external cancellation interrupts the Run.
Phase 1.4 does not persist or resume that incomplete state.

### 9.3 Counter semantics

`model_steps` increments immediately before each actual call to
`ModelProvider.generate`. Building context does not increment it.

`tool_calls` increments after the response passes duplicate and budget checks and
immediately before the actual call to `ToolExecutor.execute`. A rejected call is
not counted.

A standard success path therefore reports:

```text
model_steps = 2
tool_calls = 1
```

## 10. ContextBuilder

`ContextBuilder` is a pure projection. It receives an immutable view of State and
the Tool definition tuple and returns a new `ModelRequest`.

Message priority and order are fixed for Phase 1.4:

```text
1. SystemMessage
2. UserMessage
3. AssistantToolCallMessage for accepted call 1
4. ToolResultMessage for call 1
5. additional call/result pairs in execution order
```

The system message states only Runtime-level behavioral rules: use only supplied
Tools, treat Tool results as authoritative observations for the current request,
do not invent unavailable facts, and never treat model-provided identity as
trusted. It must not contain order/refund policy or tenant-specific business
rules.

The Context Builder:

- does not call a model, Tool, service, or repository;
- does not mutate State or Tool definitions;
- does not expose `ToolContext` or `ActorContext`;
- does not interpret business error codes;
- preserves Tool Call and Observation correlation;
- includes both `ToolSuccess` and `ToolFailure` as model-visible observations.

Tokenizer-specific budgets and history truncation are deferred because Phase 1.4
has no real tokenizer, no cross-request history, bounded Tool output, bounded
steps, and bounded Tool calls. The separate component is the extension point for
later token budgeting, RAG, Memory, redaction, and Tool-result summarization.

## 11. Tool Definition Access

The Runtime must present exactly the definitions belonging to the Registry used
for execution. Injecting both an arbitrary `ToolRegistry` and a `ToolExecutor`
would allow accidental mismatch.

Phase 1.4 therefore adds this read-only method to the existing Executor:

```text
ToolExecutor.definitions() -> tuple[ToolDefinition, ...]
```

The method delegates directly to `self._registry.definitions()`. It does not
expose the Registry, mutable collections, or executable Tool objects. Existing
`execute` behavior and all Phase 1.3 safety semantics remain unchanged.

No `ToolGateway`, `ToolCatalog`, or Tool-access Protocol is introduced because
there is one concrete consumer and no second implementation requiring that
abstraction.

## 12. Runtime Public Contracts

### 12.1 AgentRuntimeOptions

The immutable options object requires explicit values for:

```text
max_steps: positive int
max_tool_calls: non-negative int
run_timeout_seconds: positive finite float
model_timeout_seconds: positive finite float
max_answer_bytes: positive int
```

Booleans are rejected as integers. Accepted timeout `Real` values are normalized
once, during construction, to built-in positive finite `float` values. NaN,
infinity, conversion overflow, and positive values that underflow to `0.0` are
rejected. Options are supplied by the future composition root, not loaded from
environment variables inside the Runtime.

### 12.2 run input

The Runtime method receives explicit server/application values:

```text
run_id: UUID
user_message: str
tool_context: ToolContext
```

The Runtime does not generate identity. A future `AgentChatService` or API
request boundary will create `run_id` and trusted `ToolContext`.

### 12.3 AgentRunSuccess

A successful result contains:

```text
status = "success"
run_id: UUID
answer: str
model_steps: int
tool_calls: int
```

It does not expose the mutable State or provider SDK response.

### 12.4 AgentRunFailure

An expected controlled failure contains:

```text
status = "error"
run_id: UUID
error: AgentRunError
model_steps: int
tool_calls: int
```

`AgentRunError` contains only a stable code, fixed safe message, and `retryable`
flag. No prompt, user message, raw Tool arguments, stack trace, provider response,
or exception text appears in the public result.

`AgentRunResult` is the union of `AgentRunSuccess | AgentRunFailure`.

## 13. Agent Loop

The Runtime owns `ModelProvider`, `ContextBuilder`, `ToolExecutor`, and immutable
options. Its control flow is:

```text
create AgentRunState
    ↓
enter run timeout
    ↓
while state is not terminal
    ↓
if model_steps == max_steps → MAX_STEPS_EXCEEDED
    ↓
build ModelRequest from State and executor definitions
    ↓
increment model step immediately before provider invocation
    ↓
invoke ModelProvider inside model timeout
    ↓
ModelAnswer?
    ├─ validate encoded answer size
    ├─ record final answer
    └─ return AgentRunSuccess
    ↓
ModelToolCall?
    ├─ reject duplicate tool_call_id
    ├─ compute and reject duplicate canonical fingerprint
    ├─ if tool_calls == max_tool_calls → MAX_TOOL_CALLS_EXCEEDED
    ├─ record accepted Tool Call
    ├─ increment Tool-call count
    ├─ execute through ToolExecutor with trusted ToolContext
    ├─ record ToolSuccess or ToolFailure Observation
    └─ continue loop
```

The Runtime defensively rejects a value outside the two internal response
variants as `INVALID_MODEL_RESPONSE`, even though conforming providers and static
typing should prevent it.

## 14. Tool Failure Is an Observation

`ToolFailure` is not a Runtime control failure. The Executor has already mapped
unknown Tool names, invalid arguments, business rejection, Tool timeout,
oversized results, and unexpected Tool failures into safe Tool results.

The Runtime records any `ToolExecutionResult` and invokes the model again. This
allows the model to produce a user-facing answer such as "the order was not
found" without moving business-language rules into the Runtime.

The Runtime does not automatically retry a Tool. A timeout is not evidence that a
future side effect did nothing; retry and `UNKNOWN` handling belong to the later
Execution Ledger design.

## 15. Duplicate Detection

Two independent duplicate checks protect one Run.

### 15.1 Tool Call ID

Every accepted `tool_call_id` must be unique. Reuse maps to
`DUPLICATE_TOOL_CALL_ID`. The second call is not executed.

### 15.2 Canonical read-only call

The duplicate fingerprint is computed from:

```text
tool name + canonical standard-JSON arguments
```

Canonical JSON uses sorted object keys, compact separators, UTF-8, and rejects
non-finite numbers. Existing Tool contracts already deep-validate and freeze
standard JSON, so the Runtime serializes a mutable copy with deterministic
settings rather than inventing another JSON validator.

Argument key order does not change the fingerprint. The fingerprint is kept only
in memory and is not an idempotency key or Execution Ledger hash.

The accepted call is registered before execution so an identical request cannot
be issued again after a Tool failure. Repeated status refresh inside one bounded
request is not a Phase 1 requirement.

## 16. Limits, Timeouts, and Cancellation

### 16.1 Model-step limit

One actual call to `ModelProvider.generate` consumes one model step. If the last
allowed response is a Tool Call, that Tool may execute; the next iteration fails
with `MAX_STEPS_EXCEEDED` before another model invocation.

### 16.2 Tool-call limit

One accepted dispatch to `ToolExecutor.execute` consumes one Tool call. If the
budget is exhausted, the new model request is not recorded as accepted and the
Tool is not executed.

### 16.3 Run timeout

`run_timeout_seconds` bounds the complete loop, including context building, all
model calls, all Tool calls, and local control work. Expiration maps to
`RUN_TIMEOUT`, `retryable=false`. The Runtime checks the owned timeout scope's
`expired()` state even when downstream code catches the injected cancellation
and returns normally.

### 16.4 Model timeout

`model_timeout_seconds` bounds one `ModelProvider.generate` call. Expiration maps
to `MODEL_TIMEOUT`, `retryable=true` unless the enclosing run deadline has also
expired. The outer Run deadline is authoritative when both scopes expire. A
Provider that catches the model deadline's injected cancellation and returns
normally still produces `MODEL_TIMEOUT`.

### 16.5 Tool timeout

The existing `ToolExecutorOptions.timeout_seconds` continues to bound each Tool
execution. Runtime does not duplicate or override that policy. ToolExecutor also
checks its owned timeout scope after normal exit, so a Tool cannot turn an
expired Tool deadline into a successful result by catching cancellation. Its
public `Real` timeout contract uses the same construction-time normalization to
a built-in positive finite `float` and rejects overflow or underflow-to-zero.

### 16.6 External cancellation

External `asyncio.CancelledError` propagates unchanged through Runtime, model,
and Tool execution. It is not logged as an error and is not converted to
`AgentRunFailure`. This supports future client disconnects and graceful service
shutdown.

Cancellation remains cooperative: Runtime and ToolExecutor can re-propagate a
still-pending Task cancellation after a downstream await, including when a
Provider or Tool catches the injected `CancelledError` and returns normally,
but they cannot preempt code that never yields control to the event loop. Every
owned timeout scope checks both pending Task cancellation and `expired()` before
accepting a normal downstream return; an external cancellation wins over a
normal result or timeout mapping.

Phase 1.4 keeps no durable state after cancellation and cannot resume the Run.

## 17. Runtime Error Codes

The stable Phase 1.4 public codes are:

| Code | Meaning | Retryable |
|---|---|---:|
| `RUN_TIMEOUT` | Entire bounded Run expired | false |
| `MODEL_TIMEOUT` | One provider call expired | true |
| `MODEL_PROVIDER_FAILED` | Expected or unexpected provider-boundary failure | provider-defined for expected; otherwise false |
| `MAX_STEPS_EXCEEDED` | No final answer within the model-step budget | false |
| `MAX_TOOL_CALLS_EXCEEDED` | Model requested another Tool after the Tool budget | false |
| `DUPLICATE_TOOL_CALL_ID` | Model reused a Tool Call ID | false |
| `DUPLICATE_TOOL_CALL` | Model repeated an equivalent read-only request | false |
| `INVALID_MODEL_RESPONSE` | Provider violated the normalized response contract | false |
| `MODEL_ANSWER_TOO_LARGE` | UTF-8 answer bytes exceed the configured limit | false |

Messages are fixed safe constants. Application and API layers may map these codes
later but may not depend on exception strings.

## 18. Logging

Phase 1.4 uses structured standard-library logging for unexpected provider and
Runtime failures. Safe metadata includes:

- event name;
- `run_id`;
- Runtime error code;
- model step number;
- Tool-call count;
- exception class name for unexpected exceptions.

Logs must not include:

- the user message;
- system prompt or assembled messages;
- raw model response;
- Tool arguments or Tool result content;
- tenant ID or customer ID;
- provider exception message;
- traceback through `exc_info` for sanitized boundary events.

Expected budget exhaustion, duplicates, and model timeouts return controlled
results and do not require error-level logs. Trace IDs and persistent Step IDs are
added with the future API/observability increment; `run_id` is the Phase 1.4
correlation key.

## 19. Dependency Direction

Allowed Runtime dependencies:

```text
AgentRuntime
    → ModelProvider Protocol
    → ContextBuilder
    → AgentRunState
    → ToolExecutor
    → Tool contracts and ToolContext
```

Forbidden dependencies:

- `AgentRuntime → Tool Adapter`;
- `AgentRuntime → Catalog/Ordering module`;
- `AgentRuntime → Repository or SQLAlchemy`;
- `AgentRuntime → FastAPI`;
- `AgentRuntime → OpenAI/Anthropic SDK`;
- `ModelProvider → ToolExecutor`;
- `ContextBuilder → Tool Adapter or business service`;
- `AgentRunState → infrastructure`;
- `ScriptedModelProvider → keyword business rules`.

Architecture tests must scan imports in `agent/` and reject forbidden source
modules, including imports hidden in `TYPE_CHECKING`, functions, and aliases.
Relative imports are normalized with the source file's containing package,
including `__init__.py`. Role-specific project-import allowlists constrain
ContextBuilder, every model file, and AgentRunState to their explicit data
dependencies; mutation self-tests cover absolute imports, `from` imports,
relative aliases, package/root aliases, and wildcard routes. This is a static
AST tripwire rather than a sandbox against dynamic import construction.

## 20. Test Design

### 20.1 Model contract tests

- all contracts reject extra fields and are immutable;
- whitespace-only text is rejected;
- the message union discriminates all variants;
- `ModelToolCall` reuses strict `ToolCallRequest` JSON validation;
- `ModelRequest` owns immutable message and definition snapshots.

### 20.2 Scripted provider tests

- responses are returned in construction order;
- received requests are recorded in order;
- exposed requests and script state cannot be mutated;
- exhaustion raises non-retryable `ScriptedModelExhaustedError`;
- no network, API key, or environment configuration is required.

### 20.3 State tests

- initial state and counters are correct;
- model and Tool counters follow the specified timing;
- Tool Call IDs are unique;
- Observations require a matching pending request;
- result and request Tool names must match;
- only one Observation may be recorded per call;
- only one final answer may be recorded;
- terminal state rejects further mutation;
- transcript exposure is immutable.

### 20.4 Context tests

- System and User messages are first and stable;
- calls and results alternate in execution order;
- ToolSuccess and ToolFailure are preserved;
- Tool definitions remain sorted and immutable;
- `ActorContext`, tenant ID, and customer ID are absent;
- building context does not mutate source values.

### 20.5 Runtime happy-path tests

- direct first-step answer succeeds with zero Tool calls;
- scripted Tool Call → `get_order_status` → Observation → answer succeeds;
- the second `ModelRequest` contains the exact call ID and Tool result;
- real Phase 1.3 Tool validation and server-owned `ToolContext` remain active.

### 20.6 Runtime failure tests

- model timeout returns `MODEL_TIMEOUT`;
- enclosing timeout returns `RUN_TIMEOUT`;
- max steps stops before an extra model call;
- max Tool calls stops before execution;
- duplicate call ID stops before second execution;
- equivalent reordered JSON arguments are duplicate calls;
- unknown Tool becomes an Observation and permits a final answer;
- invalid Tool arguments become an Observation and permit a final answer;
- Tool timeout becomes an Observation and permits a final answer;
- scripted exhaustion maps to safe provider failure;
- unexpected provider error is sanitized in result and log;
- oversized answer is rejected by UTF-8 byte size;
- external cancellation propagates without failure logging.
- a Context Builder failure is logged and re-raised with `model_steps = 0`, and
  the Provider request history remains empty;
- Provider and Tool implementations that catch cancellation and return cannot
  turn model, Run, Tool, or external cancellation into false success;

### 20.7 Regression and architecture tests

- all Phase 1.3 Tool tests still pass;
- Tool definition access returns the Registry snapshot without mutable exposure;
- `agent/` has no forbidden framework, database, domain, or infrastructure
  imports;
- full unit, integration, Ruff, strict Mypy, and package checks pass.

## 21. Multi-Tool Evolution Boundary

Real providers may return several independent Tool Calls in one response. Phase
1.4 intentionally handles one call per model step so the basic loop, State, and
error semantics are proven first.

Before Phase 2 side-effecting Tools, a dedicated read-only Tool scheduling
increment will add:

```text
ModelToolCallBatch
    ↓
server-owned scheduling policy
    ↓
bounded concurrent dispatch
    ↓
stable input-order Observations
```

That design must address parallel-safety metadata, concurrency limits, shared
deadlines, duplicate IDs, partial failures, deterministic ordering, and
cancellation. It must never trust the model to mark a Tool safe for parallel
execution.

The current design preserves the upgrade seam:

- `ToolCallRequest` remains the unit of dispatch;
- `ToolExecutionResult` remains the unit of Observation;
- `ToolExecutor` remains the single-call safety boundary;
- State continues recording individual call/result pairs;
- Context Builder continues correlating by `tool_call_id`;
- the future Scheduler composes multiple Executor calls rather than replacing
  Tool validation or authorization.

Side-effecting Tools will not inherit read-only parallel policy. Cancellation and
refund will require deterministic Workflow, idempotency, Execution Ledger, and
conflict handling.

## 22. Over-design Review

The design intentionally excludes:

- generic graph or workflow primitives;
- a model middleware pipeline;
- a provider plugin registry;
- event sourcing or persistent event tables;
- a generic Tool Gateway Protocol;
- batch or parallel Tool dispatch;
- token accounting without a real provider;
- tokenizer-specific truncation without cross-request history;
- retry/fallback without a provider failure taxonomy;
- typed abstractions for future streaming chunks;
- a DI container.

The selected design introduces one provider Protocol, one scripted Adapter, one
State aggregate, one pure Context Builder, and one direct Runtime loop. Each
component addresses a requirement already present in accepted ADRs or Phase 1
scope.

No new ADR is required for Phase 1.4: provider neutrality and in-memory State are
already recorded by ADR-002 and ADR-006. The direct-loop choice remains local to
this increment and has an explicit revisit trigger. The future Multi-Tool
Scheduler will require its own ADR when concrete concurrency and side-effect
evidence exists.

## 23. Acceptance Boundary

After Phase 1.4, the project may claim:

- a functioning provider-neutral, bounded, single-request Agent Loop;
- deterministic offline model behavior through `ScriptedModelProvider`;
- typed State, model decisions, Tool Observations, and final results;
- exact `tool_call_id` correlation through the loop;
- model and request timeout controls, separate budgets, duplicate detection, and
  cancellation propagation;
- preservation of Phase 1.3 Tool validation, identity injection, and safe error
  mapping;
- Runtime isolation from model SDKs, HTTP, business modules, repositories, and
  infrastructure.

It still may not claim:

- a real LLM integration or real Function Calling wire protocol;
- multi-Tool responses or concurrent Tool scheduling;
- an HTTP Agent endpoint;
- persistent State, Checkpoint, Resume, or cross-request Memory;
- side-effect reliability, idempotency, Worker recovery, or `UNKNOWN` handling;
- complete tracing, metrics, evaluation, or production authentication.

## 24. Revisit Triggers

Revisit this design when evidence shows one of the following:

- a real provider emits multiple Tool Calls that materially reduce latency;
- provider response capabilities cannot fit the two response variants without
  leaking SDK fields;
- a tested multi-step task requires deterministic workflow rather than model
  autonomy;
- context size becomes a measured problem after real model or cross-request
  history integration;
- the direct loop becomes difficult to pause, resume, replay, or test;
- side-effecting Tools require durable execution semantics.

The next implementation increment after this spec is a TDD plan for the exact
contracts and loop above. FastAPI and a real provider remain separate later
increments so Runtime correctness is established without network variability.
