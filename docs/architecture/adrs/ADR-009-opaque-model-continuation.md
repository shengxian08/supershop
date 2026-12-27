# ADR-009: Preserve Provider Continuation as Opaque Request-local State

- Status: Accepted
- Date: 2026-09-02

## Context

The provider-neutral Runtime currently stores only a normalized Tool Call and
its Observation. OpenAI Responses can also return reasoning and other ordered
output items that must accompany a later `function_call_output` when state is
managed manually. Reconstructing only the function call loses required provider
protocol state. Keeping that state inside a shared Provider instance would also
mix concurrent Agent Runs.

## Decision

Add a small provider-neutral `ModelContinuation` containing a bounded format
identifier and deeply immutable strict JSON items. An optional continuation is
attached to each `ModelToolCall` and copied into the corresponding
`AssistantToolCallMessage` by `ContextBuilder`.

Runtime and State store and forward continuation but never interpret its
provider-specific fields. Duplicate Tool Call detection continues to use only
the normalized Tool name and canonical arguments. The continuation remains in
request-local memory and is not returned by the API or written to logs.

The OpenAI adapter uses format `openai.responses.output.v1`, validates that its
function call matches the normalized call ID, name, and canonical arguments,
and replays the items in their original order.

## Alternatives

### Store only `previous_response_id`

Rejected because Phase 1.6 uses `store=false` and deliberately keeps provider
state under the application's request-local control.

### Store continuation in the Provider instance

Rejected because a shared application Provider serves concurrent requests and
must not contain per-Run mutable state.

### Expose OpenAI response types to Runtime

Rejected because it violates the provider-neutral boundary and ADR-002.

### Persist continuation immediately

Rejected because Phase 1 state is intentionally in memory. Persistence would
require encryption, retention, schema versioning, migration, and checkpoint
semantics that are outside this phase.

## Consequences

- Responses function calling can be continued without hidden Provider state;
- Scripted and future Providers can use `None` or their own versioned format;
- the public model contract grows by one small opaque type and two optional
  fields;
- continuation increases request-local memory use and is therefore bounded by
  strict JSON validation and provider response-size limits;
- a future checkpoint design must version and protect continuation together
  with its Tool Call turn.

## Revisit Trigger

Revisit before persisting Agent State, supporting multiple real Providers with
incompatible continuation needs, or introducing provider-managed Conversations.
