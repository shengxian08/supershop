from pathlib import Path

import pytest

from tests.architecture import imports as import_scanner
from tests.architecture.imports import (
    PROJECT_ROOT,
    ImportReference,
    containing_package,
    import_references,
    import_references_from_source,
    imported_modules,
    imported_modules_from_source,
    matches_prefix,
    project_import_violations,
    project_import_violations_from_source,
)

AGENT_ROOT = PROJECT_ROOT / "src/ecommerce_agent/agent"

FORBIDDEN_IMPORT_PREFIXES = (
    "fastapi",
    "sqlalchemy",
    "asyncpg",
    "httpx",
    "jwt",
    "opentelemetry.sdk",
    "openai",
    "anthropic",
    "ecommerce_agent.infrastructure",
    "ecommerce_agent.modules",
    "ecommerce_agent.tools.adapters",
)


CONTEXT_ALLOWED_PROJECT_IMPORTS = {
    "ecommerce_agent.presentation.models": frozenset({"ProductSearchBlock"}),
    "ecommerce_agent.presentation.task_models": frozenset({"TaskOutcomeBlock"}),
    "ecommerce_agent.agent.models.dialogue": frozenset(
        {"DialogueMetadata", "requested_recommendation_count", "replacement_reference"}
    ),
    "ecommerce_agent.agent.models.tasks": frozenset({"TASK_INSTRUCTIONS"}),
    "ecommerce_agent.agent.models.preferences": frozenset({"RESPONSE_INSTRUCTIONS"}),
    "ecommerce_agent.agent.models.contracts": frozenset(
        {
            "AssistantToolCallMessage",
            "ModelMessage",
            "ModelRequest",
            "ModelToolCall",
            "SystemMessage",
            "ToolResultMessage",
            "UserMessage",
        }
    ),
    "ecommerce_agent.agent.runtime.state": frozenset({"AgentRunState"}),
    "ecommerce_agent.tools.contracts": frozenset({"ToolDefinition", "to_json_object"}),
}

MODEL_ALLOWED_PROJECT_IMPORTS = {
    "comparisons.py": {
        "ecommerce_agent.agent.models.dialogue": frozenset({"FactReference"}),
    },
    "interaction.py": {
        "ecommerce_agent.agent.models.tasks": frozenset({"TaskMode"}),
    },
    "contracts.py": {
        "ecommerce_agent.agent.models.preferences": frozenset({"ReasoningEffort"}),
        "ecommerce_agent.agent.models.references": frozenset(
            {"EMPTY_REFERENCES", "SessionReferences"}
        ),
        "ecommerce_agent.agent.models.usage": frozenset({"ModelUsage"}),
        "ecommerce_agent.tools.contracts": frozenset(
            {
                "JsonObject",
                "ToolCallRequest",
                "ToolDefinition",
                "ToolExecutionResult",
                "to_json_object",
                "to_mutable_json_object",
            }
        ),
    },
    "references.py": {
        "ecommerce_agent.agent.models.tasks": frozenset({"TaskMode"}),
        "ecommerce_agent.agent.models.dialogue": frozenset({"QuestionField", "TurnIntent"}),
    },
    "errors.py": {"ecommerce_agent.agent.models.usage": frozenset({"ModelUsage"})},
    "scripted.py": {
        "ecommerce_agent.agent.models.contracts": frozenset({"ModelRequest", "ModelResponse"}),
        "ecommerce_agent.agent.models.errors": frozenset({"ScriptedModelExhaustedError"}),
    },
    "__init__.py": {},
}

STATE_ALLOWED_PROJECT_IMPORTS = {
    "ecommerce_agent.agent.models.dialogue": frozenset(
        {
            "RevisionPlan", "bound_revision_target", "bounded_product_position",
            "replacement_reference",
        }
    ),
    "ecommerce_agent.agent.runtime.shopping_answers": frozenset(
        {"_saved_subjects", "previous_outcome"}
    ),
    "ecommerce_agent.presentation.models": frozenset({"Presentation"}),
    "ecommerce_agent.agent.models.interaction": frozenset({"UiContext", "WorkflowPlan"}),
    "ecommerce_agent.agent.runtime.interaction": frozenset({"InteractionDecision"}),
    "ecommerce_agent.agent.runtime.dialogue": frozenset({"DialogueDecision"}),
    "ecommerce_agent.agent.runtime.budget": frozenset({"RunBudget"}),
    "ecommerce_agent.agent.models.tasks": frozenset({"TaskMode"}),
    "ecommerce_agent.agent.models.preferences": frozenset({"ResponseMode", "ReasoningEffort"}),
    "ecommerce_agent.agent.models.references": frozenset({"EMPTY_REFERENCES", "SessionReferences"}),
    "ecommerce_agent.agent.models.usage": frozenset({"RunUsage"}),
    "ecommerce_agent.agent.models.contracts": frozenset(
        {
            "ConversationMessage",
            "ModelAnswer",
            "ModelToolCall",
            "UserMessage",
            "validate_completed_history",
        }
    ),
    "ecommerce_agent.agent.runtime.errors": frozenset(
        {
            "DuplicateToolCallError",
            "DuplicateToolCallIdError",
            "DuplicateToolObservationError",
            "PendingToolCallError",
            "TerminalStateError",
            "ToolObservationNameMismatchError",
            "UnknownToolCallObservationError",
        }
    ),
    "ecommerce_agent.tools.contracts": frozenset(
        {"ToolExecutionResult", "ToolSuccess", "ToolFailure"}
    ),
}


def has_forbidden_context_import(references: tuple[ImportReference, ...]) -> bool:
    for reference in references:
        if reference.module == "ecommerce_agent.tools.contracts" and reference.imported_name in (
            None,
            "*",
            "ToolContext",
        ):
            return True
        if reference.module == "ecommerce_agent.tools" and reference.imported_name in (
            None,
            "*",
            "contracts",
        ):
            return True
        if reference.module == "ecommerce_agent" and reference.imported_name in (
            None,
            "*",
            "tools",
        ):
            return True
    return False


def test_import_scanner_expands_from_import_aliases() -> None:
    modules = imported_modules_from_source("from ecommerce_agent import infrastructure, modules\n")
    assert "ecommerce_agent.infrastructure" in modules
    assert "ecommerce_agent.modules" in modules


def test_relative_imports_are_normalized_to_forbidden_modules() -> None:
    modules = imported_modules_from_source(
        "from ... import infrastructure\nfrom ...modules import ordering\n",
        package="ecommerce_agent.agent.runtime",
    )

    assert "ecommerce_agent.infrastructure" in modules
    assert "ecommerce_agent.modules.ordering" in modules
    assert any(
        matches_prefix(module, prefix) for module in modules for prefix in FORBIDDEN_IMPORT_PREFIXES
    )


def test_path_scanner_uses_containing_package_for_init_and_module(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_root = tmp_path / "src"
    runtime_root = source_root / "ecommerce_agent" / "agent" / "runtime"
    runtime_root.mkdir(parents=True)
    init_path = runtime_root / "__init__.py"
    module_path = runtime_root / "context.py"
    init_path.write_text("from ... import infrastructure\n", encoding="utf-8")
    module_path.write_text("from ...modules import ordering\n", encoding="utf-8")
    monkeypatch.setattr(import_scanner, "PROJECT_ROOT", tmp_path)

    assert containing_package(init_path) == "ecommerce_agent.agent.runtime"
    assert containing_package(module_path) == "ecommerce_agent.agent.runtime"
    assert "ecommerce_agent.infrastructure" in imported_modules(init_path)
    assert "ecommerce_agent.modules.ordering" in imported_modules(module_path)


@pytest.mark.parametrize(
    "source",
    (
        "import ecommerce_agent.tools.contracts as contracts\n",
        "from ecommerce_agent.tools import contracts\n",
        "from ecommerce_agent.tools import *\n",
        "from ecommerce_agent.tools.contracts import *\n",
        "from ecommerce_agent.tools.contracts import ToolContext\n",
        "from ...tools import contracts\n",
        "from ...tools import *\n",
        "from ...tools.contracts import ToolContext\n",
        "import ecommerce_agent.tools as tool_package\n",
        "from ecommerce_agent import tools as tool_package\n",
        "from ... import tools as tool_package\n",
        "import ecommerce_agent as root\n",
        "from ecommerce_agent import *\n",
    ),
)
def test_context_guard_rejects_tool_contracts_escape_hatches(source: str) -> None:
    references = import_references_from_source(
        source,
        package="ecommerce_agent.agent.runtime",
    )

    assert has_forbidden_context_import(references)


def test_context_guard_allows_tool_definition_symbol() -> None:
    references = import_references_from_source(
        "from ecommerce_agent.tools.contracts import ToolDefinition\n",
        package="ecommerce_agent.agent.runtime",
    )

    assert not has_forbidden_context_import(references)


@pytest.mark.parametrize(
    "source",
    (
        "import ecommerce_agent.security as security_package\n",
        "from ecommerce_agent import security as security_package\n",
        "from ... import security as security_package\n",
        "from ecommerce_agent.security import *\n",
        "from ...security import *\n",
        "from ecommerce_agent.tools.executor import ToolExecutor\n",
        "from ...tools import executor as executor_module\n",
        "from ecommerce_agent.tools.registry import *\n",
        "import ecommerce_agent as root\n",
        "from ecommerce_agent import *\n",
    ),
)
def test_context_role_guard_rejects_static_dependency_escapes(source: str) -> None:
    assert project_import_violations_from_source(
        source,
        package="ecommerce_agent.agent.runtime",
        allowed=CONTEXT_ALLOWED_PROJECT_IMPORTS,
    )


@pytest.mark.parametrize(
    "source",
    (
        "import ecommerce_agent.tools.executor as execution\n",
        "from ecommerce_agent.tools import executor as execution\n",
        "from ...tools import registry as registry_module\n",
        "from ecommerce_agent.agent.runtime import *\n",
        "from .. import runtime as runtime_package\n",
        "import ecommerce_agent as root\n",
    ),
)
def test_model_role_guard_rejects_execution_and_runtime_escapes(source: str) -> None:
    assert project_import_violations_from_source(
        source,
        package="ecommerce_agent.agent.models",
        allowed=MODEL_ALLOWED_PROJECT_IMPORTS["contracts.py"],
    )


@pytest.mark.parametrize(
    "source",
    (
        "from ecommerce_agent.tools.executor import ToolExecutor\n",
        "from ecommerce_agent.tools import registry as registry_module\n",
        "from .context import ContextBuilder\n",
        "from . import runtime as runtime_loop\n",
        "from ecommerce_agent.agent.runtime import *\n",
        "import ecommerce_agent as root\n",
    ),
)
def test_state_role_guard_rejects_control_dependency_escapes(source: str) -> None:
    assert project_import_violations_from_source(
        source,
        package="ecommerce_agent.agent.runtime",
        allowed=STATE_ALLOWED_PROJECT_IMPORTS,
    )


def test_agent_package_does_not_import_forbidden_layers() -> None:
    violations: list[tuple[str, str]] = []
    for path in sorted(AGENT_ROOT.rglob("*.py")):
        for module in imported_modules(path):
            if any(matches_prefix(module, prefix) for prefix in FORBIDDEN_IMPORT_PREFIXES):
                violations.append((str(path.relative_to(PROJECT_ROOT)), module))
    assert violations == []


def test_model_contracts_do_not_import_tool_execution() -> None:
    modules = imported_modules(AGENT_ROOT / "models/contracts.py")
    assert "ecommerce_agent.tools.executor" not in modules
    assert "ecommerce_agent.tools.registry" not in modules


def test_context_builder_does_not_import_trusted_actor_context() -> None:
    references = import_references(AGENT_ROOT / "runtime/context.py")
    modules = imported_modules(AGENT_ROOT / "runtime/context.py")
    assert "ecommerce_agent.security.actor" not in modules
    assert not has_forbidden_context_import(references)


def test_context_builder_project_imports_follow_role_allowlist() -> None:
    path = AGENT_ROOT / "runtime/context.py"
    assert project_import_violations(path, CONTEXT_ALLOWED_PROJECT_IMPORTS) == ()


def test_model_project_imports_follow_role_allowlists() -> None:
    violations: list[tuple[str, ImportReference]] = []
    for path in sorted((AGENT_ROOT / "models").glob("*.py")):
        allowed = MODEL_ALLOWED_PROJECT_IMPORTS.get(path.name, {})
        violations.extend(
            (path.name, reference) for reference in project_import_violations(path, allowed)
        )
    assert violations == []


def test_agent_run_state_project_imports_follow_role_allowlist() -> None:
    path = AGENT_ROOT / "runtime/state.py"
    assert project_import_violations(path, STATE_ALLOWED_PROJECT_IMPORTS) == ()


def test_runtime_continuation_boundary_has_no_openai_name_or_import() -> None:
    for path in (
        AGENT_ROOT / "runtime/context.py",
        AGENT_ROOT / "runtime/runtime.py",
        AGENT_ROOT / "runtime/state.py",
    ):
        assert "openai" not in path.read_text(encoding="utf-8").lower()


def test_runtime_boundary_has_no_httpx_name_or_import() -> None:
    for path in (
        AGENT_ROOT / "runtime/context.py",
        AGENT_ROOT / "runtime/runtime.py",
        AGENT_ROOT / "runtime/state.py",
        AGENT_ROOT / "models/contracts.py",
        AGENT_ROOT / "models/errors.py",
    ):
        assert "httpx" not in path.read_text(encoding="utf-8").lower()


def test_runtime_continuation_boundary_does_not_interpret_provider_fields() -> None:
    for path in (
        AGENT_ROOT / "runtime/context.py",
        AGENT_ROOT / "runtime/runtime.py",
        AGENT_ROOT / "runtime/state.py",
    ):
        source = path.read_text(encoding="utf-8")
        assert ".continuation.format" not in source
        assert ".continuation.items" not in source
