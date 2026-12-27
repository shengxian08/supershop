import ast
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def test_imported_modules_expands_from_import_aliases() -> None:
    modules = _imported_modules_from_source(
        "from ecommerce_agent import infrastructure, modules, tools\n"
    )

    assert {
        "ecommerce_agent.infrastructure",
        "ecommerce_agent.modules",
        "ecommerce_agent.tools",
    } <= modules


def imported_modules(relative_path: str) -> set[str]:
    source = (PROJECT_ROOT / relative_path).read_text(encoding="utf-8")
    return _imported_modules_from_source(source)


def _imported_modules_from_source(source: str) -> set[str]:
    tree = ast.parse(source)
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def test_ordering_application_and_domain_do_not_import_tool_layer() -> None:
    paths = (
        "src/ecommerce_agent/modules/ordering/models.py",
        "src/ecommerce_agent/modules/ordering/ports.py",
        "src/ecommerce_agent/modules/ordering/queries.py",
        "src/ecommerce_agent/modules/ordering/errors.py",
    )

    for path in paths:
        assert not any(
            module.startswith("ecommerce_agent.tools")
            for module in imported_modules(path)
        )


def test_concrete_tool_adapter_does_not_import_infrastructure() -> None:
    modules = imported_modules(
        "src/ecommerce_agent/tools/adapters/get_order_status.py"
    )

    assert not any(module.startswith("sqlalchemy") for module in modules)
    assert not any(
        module.startswith("ecommerce_agent.infrastructure")
        for module in modules
    )


def test_generic_executor_does_not_import_ordering_business_module() -> None:
    modules = imported_modules("src/ecommerce_agent/tools/executor.py")

    assert not any(
        module.startswith("ecommerce_agent.modules")
        for module in modules
    )
