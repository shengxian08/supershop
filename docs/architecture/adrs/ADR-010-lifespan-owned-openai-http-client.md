# ADR-010: Use a Lifespan-owned HTTPX Client for the OpenAI Adapter

- Status: Accepted
- Date: 2026-09-02

## Context

The existing `bootstrap.create_app` receives a caller-owned `ModelProvider` and
owns only the SQLAlchemy Engine. A real OpenAI adapter needs a reusable async
HTTP connection pool and a Secret-backed configuration path. Creating a Client
per request would repeat connection setup; creating one at import time would
make tests, reload, startup failure, and shutdown ownership unpredictable.

## Decision

Keep the existing injected factory and its caller-owned Provider semantics.
Add a separate configured OpenAI application factory whose FastAPI lifespan
creates and closes one shared `httpx.AsyncClient`. Both factories reuse one
private composition path for Repository, Service, Tool, Runtime, and API wiring.

The OpenAI adapter receives the Client through constructor injection and does
not close it. `ModelProvider` does not gain a lifecycle method. A zero-argument
development Uvicorn factory loads Settings only when called and refuses
production mode without a real Actor resolver.

## Alternatives

### Add `owns_provider` to the existing factory

Rejected because a Boolean flag makes lifecycle ownership implicit and easy to
misconfigure.

### Add `close()` to every ModelProvider

Rejected because many providers have no resource or borrow a resource owned
elsewhere. Capability and resource ownership are separate concerns.

### Create AsyncClient inside every `generate()` call

Rejected because it loses connection-pool reuse and adds repeated DNS, TCP, and
TLS setup.

### Create a module-level application and Client

Rejected because import would read Secrets and create long-lived resources,
while reload and test lifecycles could leak or reuse closed clients.

## Consequences

- HTTP connections are reused for the application lifespan;
- caller-injected Scripted Providers remain unaffected and require no OpenAI
  configuration;
- startup failures and shutdown have one explicit cleanup boundary;
- configured and injected paths require careful shared composition tests;
- a production entrypoint and production authentication remain separate work.

## Revisit Trigger

Revisit when production hosting, multiple Provider clients, dynamic credential
rotation, or independently scaled model gateways introduce proven lifecycle
requirements.
