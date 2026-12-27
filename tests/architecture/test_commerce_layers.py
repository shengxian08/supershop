from pathlib import Path

import pytest

from tests.architecture.imports import PROJECT_ROOT, imported_modules, matches_prefix

SOURCE = PROJECT_ROOT / "src/ecommerce_agent"


@pytest.mark.parametrize("module", ("ordering", "catalog"))
def test_business_contracts_remain_independent_of_execution_and_infrastructure(
    module: str,
) -> None:
    forbidden = (
        "ecommerce_agent.tools", "ecommerce_agent.agent", "ecommerce_agent.api",
        "ecommerce_agent.infrastructure", "ecommerce_agent.bootstrap",
        "sqlalchemy", "asyncpg", "fastapi", "httpx",
    )
    filenames: tuple[str, ...] = ("models.py", "ports.py", "queries.py", "errors.py")
    if module == "catalog":
        filenames += ("management.py",)
    for filename in filenames:
        path = SOURCE / "modules" / module / filename
        assert path.is_file()
        assert not violations(path, forbidden)


def violations(path: Path, forbidden: tuple[str, ...]) -> set[str]:
    return {
        module
        for module in imported_modules(path)
        if any(matches_prefix(module, prefix) for prefix in forbidden)
    }


def test_ordering_snapshots_never_read_current_catalog() -> None:
    for path in (SOURCE / "modules/ordering").rglob("*.py"):
        assert not violations(path, ("ecommerce_agent.modules.catalog",))


def test_commerce_application_only_coordinates_business_ports() -> None:
    for path in (SOURCE / "commerce").rglob("*.py"):
        assert not violations(path, (
            "ecommerce_agent.infrastructure", "ecommerce_agent.api", "ecommerce_agent.bootstrap",
            "ecommerce_agent.modules.catalog.adapters", "sqlalchemy", "asyncpg", "fastapi", "httpx",
        ))


def test_image_contracts_remain_separate_from_model_database_and_http_adapters() -> None:
    for path in (SOURCE / "media").rglob("*.py"):
        assert not violations(path, (
            "ecommerce_agent.agent", "ecommerce_agent.infrastructure", "ecommerce_agent.api",
            "ecommerce_agent.bootstrap", "sqlalchemy", "asyncpg", "httpx", "PIL",
        ))


@pytest.mark.parametrize(
    "name", ("get_order", "get_order_status", "search_products", "get_product_detail"),
)
def test_every_commerce_tool_uses_business_queries_without_database_access(name: str) -> None:
    path = SOURCE / "tools/adapters" / f"{name}.py"
    assert path.is_file()
    assert not violations(path, (
        "ecommerce_agent.infrastructure", "sqlalchemy", "asyncpg", "fastapi",
        "ecommerce_agent.bootstrap", "ecommerce_agent.modules.ordering.adapters",
        "ecommerce_agent.modules.catalog.adapters",
    ))


@pytest.mark.parametrize("module", ("ordering", "catalog"))
def test_repository_ports_only_receive_explicit_scope_values(module: str) -> None:
    path = SOURCE / "modules" / module / "ports.py"
    assert path.is_file()
    assert not violations(path, ("ecommerce_agent.security",))
