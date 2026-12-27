import pytest

from tests.architecture.imports import (
    ImportReference,
    imported_modules_from_source,
    project_import_violations_from_source,
    top_level_call_references_from_source,
)


def test_semantic_scanner_expands_package_and_relative_aliases() -> None:
    modules = imported_modules_from_source(
        "from ecommerce_agent import infrastructure as infra\n"
        "from ..agent import runtime as runtime_package\n",
        package="ecommerce_agent.api.routes",
    )

    assert "ecommerce_agent.infrastructure" in modules
    assert "ecommerce_agent.api.agent.runtime" in modules


@pytest.mark.parametrize(
    ("source", "package", "expected"),
    (
        (
            "from ecommerce_agent.infrastructure import database\n",
            "ecommerce_agent.api.routes",
            ImportReference("ecommerce_agent.infrastructure", "database"),
        ),
        (
            "from ecommerce_agent.agent import runtime as runtime_package\n",
            "ecommerce_agent.api.routes",
            ImportReference("ecommerce_agent.agent", "runtime"),
        ),
        (
            "from ecommerce_agent import bootstrap\n",
            "ecommerce_agent.api.routes",
            ImportReference("ecommerce_agent", "bootstrap"),
        ),
        (
            "from ...modules import ordering\n",
            "ecommerce_agent.api.routes",
            ImportReference("ecommerce_agent.modules", "ordering"),
        ),
        (
            "from ecommerce_agent.tools import *\n",
            "ecommerce_agent.api.routes",
            ImportReference("ecommerce_agent.tools", "*"),
        ),
    ),
)
def test_project_scanner_detects_each_static_import_escape(
    source: str,
    package: str,
    expected: ImportReference,
) -> None:
    violations = project_import_violations_from_source(
        source,
        package=package,
        allowed={},
    )

    assert violations == (expected,)


def test_top_level_call_scanner_resolves_direct_and_module_aliases() -> None:
    direct = top_level_call_references_from_source(
        "from ecommerce_agent.infrastructure.database.session "
        "import build_async_engine as make_engine\n"
        "engine = make_engine(options)\n"
    )
    module_alias = top_level_call_references_from_source(
        "import sqlalchemy.ext.asyncio as sa_async\n"
        "engine = sa_async.create_async_engine(url)\n"
    )
    app_alias = top_level_call_references_from_source(
        "from ecommerce_agent.api.app import create_http_app as build_app\n"
        "app = build_app(app_name='test')\n"
    )
    direct_module = top_level_call_references_from_source(
        "import fastapi\n"
        "app = fastapi.FastAPI()\n"
    )

    assert (
        "ecommerce_agent.infrastructure.database.session.build_async_engine"
        in direct
    )
    assert "sqlalchemy.ext.asyncio.create_async_engine" in module_alias
    assert "ecommerce_agent.api.app.create_http_app" in app_alias
    assert "fastapi.FastAPI" in direct_module


def test_top_level_call_scanner_ignores_constructor_calls_inside_functions() -> None:
    references = top_level_call_references_from_source(
        "from ecommerce_agent.infrastructure.database.session "
        "import build_async_engine as make_engine\n"
        "def build() -> object:\n"
        "    return make_engine(options)\n"
    )

    assert "ecommerce_agent.infrastructure.database.session.build_async_engine" not in references


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        (
            "from ecommerce_agent.core.settings import Settings\n"
            "def create_app(settings: Settings = Settings()):\n"
            "    return settings\n",
            "ecommerce_agent.core.settings.Settings",
        ),
        (
            "import httpx\n"
            "async def create_app(*, client: object = httpx.AsyncClient()):\n"
            "    return client\n",
            "httpx.AsyncClient",
        ),
        (
            "from ecommerce_agent.infrastructure.models.openai_responses "
            "import OpenAIResponsesModelProvider\n"
            "@OpenAIResponsesModelProvider(client=client, options=options)\n"
            "def configured():\n"
            "    return None\n",
            "ecommerce_agent.infrastructure.models.openai_responses."
            "OpenAIResponsesModelProvider",
        ),
    ),
)
def test_top_level_call_scanner_detects_function_defaults_and_decorators(
    source: str,
    expected: str,
) -> None:
    references = top_level_call_references_from_source(source)

    assert expected in references


def test_top_level_call_scanner_ignores_configured_construction_inside_function_body() -> None:
    references = top_level_call_references_from_source(
        "import httpx\n"
        "from ecommerce_agent.bootstrap import create_openai_app\n"
        "from ecommerce_agent.core.settings import Settings\n"
        "from ecommerce_agent.infrastructure.models.openai_responses "
        "import OpenAIResponsesModelProvider\n"
        "def create_app():\n"
        "    settings = Settings()\n"
        "    client = httpx.AsyncClient()\n"
        "    provider = OpenAIResponsesModelProvider(client=client, options=options)\n"
        "    return create_openai_app(settings=settings)\n"
    )

    assert references == set()


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        (
            "from ecommerce_agent.core.settings import Settings\n"
            "if Settings():\n"
            "    pass\n",
            "ecommerce_agent.core.settings.Settings",
        ),
        (
            "import httpx\n"
            "for _ in httpx.AsyncClient():\n"
            "    pass\n",
            "httpx.AsyncClient",
        ),
        (
            "from ecommerce_agent.bootstrap import create_openai_app\n"
            "with create_openai_app(settings=settings):\n"
            "    pass\n",
            "ecommerce_agent.bootstrap.create_openai_app",
        ),
        (
            "from ecommerce_agent.infrastructure.models.openai_responses "
            "import OpenAIResponsesModelProvider\n"
            "match OpenAIResponsesModelProvider(client=client, options=options):\n"
            "    case _:\n"
            "        pass\n",
            "ecommerce_agent.infrastructure.models.openai_responses."
            "OpenAIResponsesModelProvider",
        ),
    ),
)
def test_top_level_call_scanner_detects_calls_in_control_flow_headers(
    source: str,
    expected: str,
) -> None:
    references = top_level_call_references_from_source(source)

    assert expected in references


def test_top_level_call_scanner_ignores_deferred_lambda_and_generator_bodies() -> None:
    references = top_level_call_references_from_source(
        "from ecommerce_agent.core.settings import Settings\n"
        "def create_app(\n"
        "    factory=lambda: Settings(),\n"
        "    values=(Settings() for item in items),\n"
        "):\n"
        "    return factory, values\n"
    )

    assert "ecommerce_agent.core.settings.Settings" not in references


def test_top_level_call_scanner_checks_eager_generator_iterable_only() -> None:
    references = top_level_call_references_from_source(
        "from ecommerce_agent.core.settings import Settings\n"
        "values = (item for item in Settings())\n"
    )

    assert "ecommerce_agent.core.settings.Settings" in references


@pytest.mark.parametrize(
    "default_expression",
    (
        "lambda value=Settings(): value",
        "(lambda: Settings())()",
    ),
)
def test_top_level_call_scanner_detects_eager_calls_within_lambda_defaults(
    default_expression: str,
) -> None:
    references = top_level_call_references_from_source(
        "from ecommerce_agent.core.settings import Settings\n"
        f"def create_app(value={default_expression}):\n"
        "    return value\n"
    )

    assert "ecommerce_agent.core.settings.Settings" in references


@pytest.mark.parametrize(
    ("source", "expected"),
    (
        (
            "import fastapi\n"
            "if True:\n"
            "    app = fastapi.FastAPI()\n",
            "fastapi.FastAPI",
        ),
        (
            "from ecommerce_agent.infrastructure.database.session "
            "import build_async_engine as make_engine\n"
            "try:\n"
            "    engine = make_engine(options)\n"
            "except RuntimeError:\n"
            "    pass\n",
            "ecommerce_agent.infrastructure.database.session.build_async_engine",
        ),
        (
            "import fastapi\n"
            "with resource:\n"
            "    app = fastapi.FastAPI()\n",
            "fastapi.FastAPI",
        ),
        (
            "import fastapi\n"
            "for _ in ():\n"
            "    app = fastapi.FastAPI()\n",
            "fastapi.FastAPI",
        ),
        (
            "import fastapi\n"
            "while False:\n"
            "    app = fastapi.FastAPI()\n",
            "fastapi.FastAPI",
        ),
        (
            "import fastapi\n"
            "match value:\n"
            "    case _:\n"
            "        app = fastapi.FastAPI()\n",
            "fastapi.FastAPI",
        ),
    ),
)
def test_top_level_call_scanner_detects_construction_in_module_control_flow(
    source: str,
    expected: str,
) -> None:
    references = top_level_call_references_from_source(source)

    assert expected in references


def test_top_level_call_scanner_resolves_relative_package_root_aliases() -> None:
    references = top_level_call_references_from_source(
        "from . import Settings as Config\n"
        "settings = Config()\n",
        package="ecommerce_agent.core",
    )

    assert "ecommerce_agent.core.Settings" in references
