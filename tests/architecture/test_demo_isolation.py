import ast
import subprocess
import sys

from tests.architecture.imports import PROJECT_ROOT


def test_production_fresh_process_import_does_not_load_demo_modules() -> None:
    result = subprocess.run(
        [sys.executable, "-c", (
            "import sys; import ecommerce_agent.entrypoints.production; "
            "assert not any(m.startswith('ecommerce_agent.demo') for m in sys.modules); "
            "assert 'ecommerce_agent.api.demo' not in sys.modules; "
            "assert 'ecommerce_agent.entrypoints.demo' not in sys.modules"
        )],
        check=False, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


def test_demo_imports_are_scoped_to_demo_composition_function() -> None:
    path = PROJECT_ROOT / "src/ecommerce_agent/bootstrap.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "create_demo_app":
            continue
        for child in ast.walk(node):
            if isinstance(child, ast.ImportFrom):
                assert not (child.module or "").startswith(
                    ("ecommerce_agent.demo", "ecommerce_agent.api.demo",
                     "ecommerce_agent.entrypoints.demo")
                )


def test_demo_entrypoint_exposes_no_dependency_or_identity_override() -> None:
    import inspect

    from ecommerce_agent.bootstrap import create_demo_app
    from ecommerce_agent.entrypoints.demo import create_app

    assert tuple(inspect.signature(create_demo_app).parameters) == ("settings",)
    assert not inspect.signature(create_app).parameters
