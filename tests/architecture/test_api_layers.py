from pathlib import Path

import pytest

from tests.architecture import imports as import_scanner
from tests.architecture.imports import (
    PROJECT_ROOT,
    ImportReference,
    import_references,
    import_references_from_source,
    imported_modules,
    imported_modules_from_source,
    matches_prefix,
    project_import_violations,
    top_level_call_references_from_source,
)

API_ROOT = PROJECT_ROOT / "src/ecommerce_agent/api"
APPLICATION_ROOT = PROJECT_ROOT / "src/ecommerce_agent/agent/application"
SOURCE_ROOT = PROJECT_ROOT / "src/ecommerce_agent"
OPENAI_PROTOCOL_PATH = SOURCE_ROOT / "infrastructure/models/openai_responses_protocol.py"
OPENAI_PROVIDER_PATH = SOURCE_ROOT / "infrastructure/models/openai_responses.py"

API_FORBIDDEN_PREFIXES = (
    "sqlalchemy",
    "asyncpg",
    "openai",
    "anthropic",
    "httpx",
    "jwt",
    "opentelemetry.sdk",
    "ecommerce_agent.agent.runtime",
    "ecommerce_agent.infrastructure",
    "ecommerce_agent.modules",
    "ecommerce_agent.tools",
    "ecommerce_agent.bootstrap",
)
APPLICATION_FORBIDDEN_PREFIXES = (
    "fastapi",
    "starlette",
    "sqlalchemy",
    "asyncpg",
    "openai",
    "anthropic",
    "httpx",
    "jwt",
    "opentelemetry.sdk",
    "ecommerce_agent.api",
    "ecommerce_agent.bootstrap",
    "ecommerce_agent.infrastructure",
    "ecommerce_agent.modules",
    "ecommerce_agent.tools.adapters",
    "ecommerce_agent.tools.executor",
    "ecommerce_agent.tools.registry",
)
OPENAI_PROTOCOL_ALLOWED_IMPORTS: dict[str, frozenset[str | None]] = {
    "ecommerce_agent.agent.models.usage": frozenset({"ModelUsage"}),
    "json": frozenset({None}),
    "collections.abc": frozenset({"Mapping"}),
    "enum": frozenset({"StrEnum"}),
    "typing": frozenset({"NoReturn"}),
    "pydantic": frozenset({"JsonValue", "ValidationError"}),
    "ecommerce_agent.agent.models.contracts": frozenset(
        {
            "AssistantMessage",
            "AssistantToolCallMessage",
            "ModelAnswer",
            "ModelContinuation",
            "ModelRequest",
            "ModelResponse",
            "ModelToolCall",
            "SystemMessage",
            "ToolResultMessage",
            "UserMessage",
        }
    ),
    "ecommerce_agent.tools.contracts": frozenset(
        {
            "JsonObject",
            "JsonValue",
            "ToolCallRequest",
            "to_json_object",
            "to_json_value",
            "to_mutable_json_object",
            "to_mutable_json_value",
        }
    ),
}
OPENAI_PROVIDER_ALLOWED_IMPORTS: dict[str, frozenset[str | None]] = {
    "json": frozenset({None}),
    "ecommerce_agent.agent.models.usage": frozenset({"ModelUsage"}),
    "asyncio": frozenset({None}),
    "logging": frozenset({None}),
    "collections.abc": frozenset({"Mapping"}),
    "dataclasses": frozenset({"dataclass"}),
    "enum": frozenset({"StrEnum"}),
    "typing": frozenset({"Literal", "NoReturn"}),
    "httpx": frozenset({None}),
    "pydantic": frozenset({"BaseModel", "ConfigDict", "Field", "SecretStr", "field_validator"}),
    "ecommerce_agent.agent.models.contracts": frozenset({"ModelRequest", "ModelResponse"}),
    "ecommerce_agent.agent.models.errors": frozenset({"ModelProviderError"}),
    "ecommerce_agent.infrastructure.models.openai_responses_protocol": frozenset(
        {
            "OpenAIResponsesProtocolError",
            "build_openai_responses_request",
            "decode_openai_responses_body",
            "parse_openai_responses_response",
            "parse_openai_usage",
        }
    ),
}

APPLICATION_ALLOWED_PROJECT_IMPORTS: dict[str, dict[str, frozenset[str]]] = {
    "task_gateway.py": {
        "ecommerce_agent.tools.contracts": frozenset(
            {"ToolCallRequest", "ToolContext", "ToolDefinition", "ToolExecutionResult"}
        )
    },
    "__init__.py": {},
    "contracts.py": {
        "ecommerce_agent.agent.models.interaction": frozenset({"UiContext", "WorkflowPlan"}),
        "ecommerce_agent.agent.models.preferences": frozenset({"ReasoningEffort", "ResponseMode"}),
        "ecommerce_agent.agent.models.tasks": frozenset({"TaskMode", "TaskOptions"}),
        "ecommerce_agent.presentation.models": frozenset({"Presentation"}),
        "ecommerce_agent.agent.runtime.contracts": frozenset({"AgentRunResult"}),
        "ecommerce_agent.security.actor": frozenset({"ActorContext"}),
        "ecommerce_agent.tools.contracts": frozenset({"ToolContext"}),
    },
    "service.py": {
        "ecommerce_agent.agent.models.interaction": frozenset({"UiContext", "WorkflowPlan"}),
        "ecommerce_agent.agent.models.preferences": frozenset({"ReasoningEffort", "ResponseMode"}),
        "ecommerce_agent.agent.models.tasks": frozenset({"TaskMode", "TaskOptions"}),
        "ecommerce_agent.agent.application.contracts": frozenset(
            {
                "AgentChatError",
                "AgentChatErrorCode",
                "AgentChatFailure",
                "AgentChatResult",
                "AgentChatSuccess",
                "AgentRunner",
                "LegacyAgentRunner",
                "InteractionOptions",
                "ReasoningOptions",
                "RequestContext",
            }
        ),
        "ecommerce_agent.agent.runtime.contracts": frozenset(
            {"AgentRunErrorCode", "AgentRunFailure", "AgentRunSuccess"}
        ),
        "ecommerce_agent.tools.contracts": frozenset({"ToolContext"}),
    },
    "persistent_contracts.py": {
        "ecommerce_agent.agent.models.interaction": frozenset({"UiContext", "WorkflowPlan"}),
        "ecommerce_agent.security.actor": frozenset({"ActorContext"}),
        "ecommerce_agent.agent.models.preferences": frozenset({"ReasoningEffort", "ResponseMode"}),
        "ecommerce_agent.agent.models.tasks": frozenset({"TaskMode", "TaskOptions"}),
        "ecommerce_agent.agent.models.references": frozenset(
            {"EMPTY_REFERENCES", "SessionReferences"}
        ),
        "ecommerce_agent.presentation.models": frozenset({"Presentation"}),
        "ecommerce_agent.agent.models.contracts": frozenset({"ConversationMessage"}),
        "ecommerce_agent.agent.runtime.contracts": frozenset({"AgentRunResult"}),
        "ecommerce_agent.sessions.models": frozenset({"RunView"}),
        "ecommerce_agent.tools.contracts": frozenset({"ToolContext"}),
    },
    "persistent.py": {
        "ecommerce_agent.agent.models.interaction": frozenset({"UiContext"}),
        "ecommerce_agent.commerce.agent_workflows": frozenset({"WorkflowError"}),
        "ecommerce_agent.observability.background": frozenset({"drain_worker_tasks"}),
        "ecommerce_agent.agent.models.preferences": frozenset({"ReasoningEffort", "ResponseMode"}),
        "ecommerce_agent.agent.models.tasks": frozenset({"TaskMode", "TaskOptions"}),
        "ecommerce_agent.execution.models": frozenset({"StepEvent"}),
        "ecommerce_agent.execution.ports": frozenset({"StepStore"}),
        "ecommerce_agent.execution.context": frozenset({"step_observer"}),
        "ecommerce_agent.agent.runtime.progress": frozenset({"observer"}),
        "ecommerce_agent.sessions.progress": frozenset({"Progress"}),
        "ecommerce_agent.agent.application.contracts": frozenset(
            {
                "RequestContext",
                "InteractionOptions",
                "ReasoningOptions",
                "RecommendationMemoryOptions",
            }
        ),
        "ecommerce_agent.agent.application.persistent_contracts": frozenset(
            {
                "ConversationInputError",
                "ConversationRunner",
                "LegacyConversationRunner",
                "PersistentChatResult",
                "WorkflowReader",
            }
        ),
        "ecommerce_agent.agent.models.contracts": frozenset(
            {
                "AssistantMessage",
                "ConversationMessage",
                "UserMessage",
            }
        ),
        "ecommerce_agent.agent.runtime.contracts": frozenset(
            {
                "AgentRunFailure",
                "AgentRunSuccess",
            }
        ),
        "ecommerce_agent.observability.telemetry": frozenset(
            {
                "NoopTelemetry",
                "SpanMetadata",
                "SpanName",
                "Telemetry",
                "WorkerEvent",
            }
        ),
        "ecommerce_agent.security.actor": frozenset({"ActorContext"}),
        "ecommerce_agent.sessions.content": frozenset({"clean_conversation_text"}),
        "ecommerce_agent.sessions.errors": frozenset(
            {
                "SessionStoreError",
                "SessionStoreErrorCode",
            }
        ),
        "ecommerce_agent.sessions.models": frozenset(
            {
                "BeginRunCommand",
                "DurableInput",
                "ExistingRun",
                "FailureCategory",
                "FinishRunCommand",
                "RunPage",
                "RunStatus",
                "RunView",
                "SessionOwner",
                "SessionPage",
                "SessionView",
                "StartedRun",
                "TurnPage",
            }
        ),
        "ecommerce_agent.sessions.ports": frozenset({"SessionStore", "DurableSessionStore"}),
        "ecommerce_agent.tools.contracts": frozenset({"ToolContext"}),
    },
}

FORBIDDEN_IMPORT_TIME_CALL_SUFFIXES = (
    ".FastAPI",
    ".create_app",
    ".create_openai_app",
    ".create_production_app",
    ".create_demo_app",
    ".create_http_app",
    ".Settings",
    ".build_async_engine",
    ".create_async_engine",
    ".AgentRuntime",
    ".ScriptedModelProvider",
    ".AsyncOpenAI",
    ".OpenAI",
    ".AsyncAnthropic",
    ".Anthropic",
    ".AsyncClient",
    ".Client",
    ".JwtTokenVerifier",
    ".OtelTelemetry",
    ".SafeOtlpHttpExporter",
    ".TracerProvider",
    ".MeterProvider",
    ".CollectorRegistry",
    ".BatchSpanProcessor",
    ".OpenAIResponsesModelProvider",
)

CONCRETE_HTTP_COMPOSITION_IMPORTS = (
    "ecommerce_agent.agent.runtime.runtime.AgentRuntime",
    "ecommerce_agent.infrastructure",
    "ecommerce_agent.tools.adapters",
)
HTTP_APP_COMPOSITION_BOUNDARIES = (
    "ecommerce_agent.api.app",
    "ecommerce_agent.api.app.create_http_app",
)


def _application_package_violations(
    application_root: Path,
    allowed_imports: dict[str, dict[str, frozenset[str]]],
) -> list[tuple[str, object]]:
    violations: list[tuple[str, object]] = []
    for path in sorted(application_root.rglob("*.py")):
        relative_path = path.relative_to(application_root).as_posix()
        allowed = allowed_imports.get(relative_path)
        if allowed is None:
            violations.append((relative_path, "unregistered application module"))
            allowed = {}
        violations.extend(
            (relative_path, reference) for reference in project_import_violations(path, allowed)
        )
        modules = imported_modules(path)
        violations.extend(
            (relative_path, module)
            for module in modules
            if any(
                matches_prefix(module, forbidden) for forbidden in APPLICATION_FORBIDDEN_PREFIXES
            )
        )
    return violations


def _is_concrete_http_composition_root(modules: set[str]) -> bool:
    return any(module in HTTP_APP_COMPOSITION_BOUNDARIES for module in modules) and all(
        any(matches_prefix(module, required) for module in modules)
        for required in CONCRETE_HTTP_COMPOSITION_IMPORTS
    )


def _openai_protocol_import_violations(
    references: tuple[ImportReference, ...],
) -> tuple[ImportReference, ...]:
    return tuple(
        reference
        for reference in references
        if reference.imported_name
        not in OPENAI_PROTOCOL_ALLOWED_IMPORTS.get(reference.module, frozenset())
    )


def _openai_provider_import_violations(
    references: tuple[ImportReference, ...],
) -> tuple[ImportReference, ...]:
    return tuple(
        reference
        for reference in references
        if reference.imported_name
        not in OPENAI_PROVIDER_ALLOWED_IMPORTS.get(reference.module, frozenset())
    )


@pytest.mark.parametrize(
    "source",
    (
        "from ecommerce_agent import infrastructure\n",
        "from ecommerce_agent.agent import runtime\n",
        "from ecommerce_agent.tools import *\n",
        "from ...modules import ordering\n",
        "import sqlalchemy as sa\n",
        "from ecommerce_agent import bootstrap\n",
    ),
)
def test_api_guard_rejects_semantic_dependency_escapes(source: str) -> None:
    modules = imported_modules_from_source(
        source,
        package="ecommerce_agent.api.routes",
    )

    assert any(
        matches_prefix(module, forbidden)
        for module in modules
        for forbidden in API_FORBIDDEN_PREFIXES
    )


@pytest.mark.parametrize(
    "source",
    (
        "from ecommerce_agent import infrastructure\n",
        "from ecommerce_agent.api import *\n",
        "from ecommerce_agent.tools import executor\n",
        "from ...modules import ordering\n",
        "import fastapi\n",
    ),
)
def test_application_guard_rejects_semantic_dependency_escapes(source: str) -> None:
    modules = imported_modules_from_source(
        source,
        package="ecommerce_agent.agent.application",
    )

    assert any(
        matches_prefix(module, forbidden)
        for module in modules
        for forbidden in APPLICATION_FORBIDDEN_PREFIXES
    )


def test_api_package_imports_only_transport_and_application_boundaries() -> None:
    violations: list[tuple[str, str]] = []
    for path in sorted(API_ROOT.rglob("*.py")):
        for module in imported_modules(path):
            if any(matches_prefix(module, forbidden) for forbidden in API_FORBIDDEN_PREFIXES):
                violations.append((str(path.relative_to(PROJECT_ROOT)), module))

    assert violations == []


def test_application_package_imports_only_its_explicit_contracts() -> None:
    assert (
        _application_package_violations(
            APPLICATION_ROOT,
            APPLICATION_ALLOWED_PROJECT_IMPORTS,
        )
        == []
    )


def test_application_guard_detects_nested_concrete_runtime_import(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    application_root = tmp_path / "src/ecommerce_agent/agent/application"
    nested_path = application_root / "nested" / "escape.py"
    nested_path.parent.mkdir(parents=True)
    nested_path.write_text(
        "from ecommerce_agent.agent.runtime.runtime import AgentRuntime\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(import_scanner, "PROJECT_ROOT", tmp_path)

    violations = _application_package_violations(
        application_root,
        APPLICATION_ALLOWED_PROJECT_IMPORTS,
    )

    assert ("nested/escape.py", "unregistered application module") in violations
    assert (
        "nested/escape.py",
        ImportReference("ecommerce_agent.agent.runtime.runtime", "AgentRuntime"),
    ) in violations


def test_only_bootstrap_composes_http_with_concrete_layers() -> None:
    bootstrap_modules = imported_modules(SOURCE_ROOT / "bootstrap.py")

    assert "fastapi" in bootstrap_modules
    assert any(module.startswith("ecommerce_agent.infrastructure") for module in bootstrap_modules)
    assert any(module.startswith("ecommerce_agent.tools.adapters") for module in bootstrap_modules)
    assert "ecommerce_agent.agent.runtime.runtime.AgentRuntime" in bootstrap_modules
    assert not any(module.startswith("alembic") for module in bootstrap_modules)


@pytest.mark.parametrize(
    "http_import",
    (
        "from ecommerce_agent.api.app import create_http_app\n",
        "from ecommerce_agent.api.app import create_http_app as http_factory\n",
        "import ecommerce_agent.api.app as http\n",
        "from ecommerce_agent.api import app as http\n",
    ),
)
def test_only_bootstrap_guard_rejects_a_second_concrete_http_composition_root(
    http_import: str,
) -> None:
    modules = imported_modules_from_source(
        "from ecommerce_agent.agent.runtime.runtime import AgentRuntime\n"
        + http_import
        + "from ecommerce_agent.infrastructure.database.session import build_async_engine\n"
        + "from ecommerce_agent.tools.adapters.get_order_status import GetOrderStatusTool\n",
        package="ecommerce_agent.composition",
    )

    assert _is_concrete_http_composition_root(modules)


def test_bootstrap_is_the_only_concrete_http_composition_root() -> None:
    violations: list[str] = []
    bootstrap_path = SOURCE_ROOT / "bootstrap.py"
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        if path == bootstrap_path:
            continue
        if _is_concrete_http_composition_root(imported_modules(path)):
            violations.append(str(path.relative_to(PROJECT_ROOT)))

    assert violations == []


def test_openai_protocol_module_remains_a_pure_infrastructure_boundary() -> None:
    assert _openai_protocol_import_violations(import_references(OPENAI_PROTOCOL_PATH)) == ()


def test_openai_provider_is_the_only_httpx_provider_adapter_boundary() -> None:
    modules = imported_modules(OPENAI_PROVIDER_PATH)

    assert "httpx" in modules
    assert not any(
        matches_prefix(module, forbidden)
        for module in modules
        for forbidden in (
            "fastapi",
            "sqlalchemy",
            "ecommerce_agent.bootstrap",
            "ecommerce_agent.api",
            "ecommerce_agent.modules",
            "ecommerce_agent.tools.adapters",
            "ecommerce_agent.agent.runtime",
        )
    )
    assert _openai_provider_import_violations(import_references(OPENAI_PROVIDER_PATH)) == ()


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        (
            "from . import transport\n",
            ImportReference("ecommerce_agent.infrastructure.models", "transport"),
        ),
        ("import requests\n", ImportReference("requests", None)),
        ("import aiohttp\n", ImportReference("aiohttp", None)),
        ("import structlog\n", ImportReference("structlog", None)),
        (
            "from ecommerce_agent.infrastructure.models import transport\n",
            ImportReference("ecommerce_agent.infrastructure.models", "transport"),
        ),
    ),
)
def test_openai_protocol_guard_rejects_every_unlisted_import(
    source: str,
    expected: ImportReference,
) -> None:
    violations = _openai_protocol_import_violations(
        import_references_from_source(
            source,
            package="ecommerce_agent.infrastructure.models",
        )
    )

    assert violations == (expected,)


def test_openai_protocol_guard_allows_only_its_declared_current_imports() -> None:
    references = import_references_from_source(
        "import json\n"
        "from collections.abc import Mapping\n"
        "from enum import StrEnum\n"
        "from typing import NoReturn\n"
        "from pydantic import JsonValue, ValidationError\n"
        "from ecommerce_agent.agent.models.contracts import ModelRequest\n"
        "from ecommerce_agent.tools.contracts import JsonObject\n",
        package="ecommerce_agent.infrastructure.models",
    )

    assert _openai_protocol_import_violations(references) == ()


def test_source_has_no_import_time_resource_or_default_provider_construction() -> None:
    violations: list[tuple[str, str]] = []
    for path in sorted(SOURCE_ROOT.rglob("*.py")):
        references = top_level_call_references_from_source(
            path.read_text(encoding="utf-8"),
            package=import_scanner.containing_package(path),
        )
        for reference in references:
            if reference.endswith(FORBIDDEN_IMPORT_TIME_CALL_SUFFIXES):
                violations.append((str(path.relative_to(PROJECT_ROOT)), reference))

    assert violations == []


@pytest.mark.parametrize(
    "qualified",
    [
        "ecommerce_agent.bootstrap.create_demo_app",
        "ecommerce_agent.bootstrap.create_production_app",
        "ecommerce_agent.infrastructure.auth.jwt_verifier.JwtTokenVerifier",
        "ecommerce_agent.infrastructure.telemetry.OtelTelemetry",
        "ecommerce_agent.infrastructure.otlp.SafeOtlpHttpExporter",
        "opentelemetry.sdk.trace.TracerProvider",
        "opentelemetry.sdk.metrics.MeterProvider",
        "prometheus_client.CollectorRegistry",
        "httpx.Client",
    ],
)
def test_import_guard_detects_new_production_resource_constructors(qualified: str) -> None:
    module, name = qualified.rsplit(".", 1)
    references = top_level_call_references_from_source(
        f"from {module} import {name} as Resource\ncreated = Resource()\n",
        package="ecommerce_agent",
    )
    assert qualified in references
    assert qualified.endswith(FORBIDDEN_IMPORT_TIME_CALL_SUFFIXES)


def test_shared_progress_data_does_not_import_runtime_or_io() -> None:
    allowed = {
        "typing": frozenset({"Literal"}),
        "pydantic": frozenset({"BaseModel", "ConfigDict", "Field"}),
        "ecommerce_agent.agent.models.usage": frozenset({"RunUsage"}),
    }
    references = import_references(SOURCE_ROOT / "sessions/progress.py")
    assert all(
        reference.module in allowed and reference.imported_name in allowed[reference.module]
        for reference in references
    )


def test_step_injection_context_does_not_load_projectors_or_tool_adapters() -> None:
    allowed = {
        "collections.abc": frozenset({"Awaitable", "Callable"}),
        "contextvars": frozenset({"ContextVar"}),
        "ecommerce_agent.execution.models": frozenset({"StepEvent"}),
    }
    references = import_references(SOURCE_ROOT / "execution/context.py")
    assert all(
        reference.module in allowed and reference.imported_name in allowed[reference.module]
        for reference in references
    )
    for path in (SOURCE_ROOT / "execution/models.py", SOURCE_ROOT / "execution/ports.py"):
        assert not any(
            matches_prefix(module, prefix)
            for module in imported_modules(path)
            for prefix in (
                "ecommerce_agent.tools",
                "ecommerce_agent.infrastructure",
                "ecommerce_agent.agent.runtime",
            )
        )
    assert not any(
        module.startswith("ecommerce_agent.execution")
        for module in imported_modules(SOURCE_ROOT / "tools/executor.py")
    )
