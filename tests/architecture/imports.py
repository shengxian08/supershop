import ast
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class ImportReference:
    module: str
    imported_name: str | None


def resolve_import_from_module(
    module: str | None,
    *,
    level: int,
    package: str | None,
) -> str | None:
    if level == 0 or package is None:
        return module
    package_parts = package.split(".")
    parent_part_count = len(package_parts) - (level - 1)
    if parent_part_count <= 0:
        return module
    parent = ".".join(package_parts[:parent_part_count])
    return f"{parent}.{module}" if module is not None else parent


def import_references_from_source(
    source: str,
    *,
    package: str | None = None,
) -> tuple[ImportReference, ...]:
    tree = ast.parse(source)
    references: list[ImportReference] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            references.extend(ImportReference(alias.name, None) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_import_from_module(
                node.module,
                level=node.level,
                package=package,
            )
            if module is not None:
                references.extend(
                    ImportReference(module, alias.name) for alias in node.names
                )
    return tuple(references)


def imported_modules_from_source(
    source: str,
    *,
    package: str | None = None,
) -> set[str]:
    modules: set[str] = set()
    for reference in import_references_from_source(source, package=package):
        modules.add(reference.module)
        if reference.imported_name is not None:
            modules.add(f"{reference.module}.{reference.imported_name}")
    return modules


def project_import_violations_from_source(
    source: str,
    *,
    package: str,
    allowed: dict[str, frozenset[str]],
) -> tuple[ImportReference, ...]:
    violations: list[ImportReference] = []
    for reference in import_references_from_source(source, package=package):
        if not matches_prefix(reference.module, "ecommerce_agent"):
            continue
        allowed_names = allowed.get(reference.module)
        if (
            allowed_names is None
            or reference.imported_name is None
            or reference.imported_name not in allowed_names
        ):
            violations.append(reference)
    return tuple(violations)


def containing_package(path: Path) -> str:
    return ".".join(path.relative_to(PROJECT_ROOT / "src").parent.parts)


def import_references(path: Path) -> tuple[ImportReference, ...]:
    return import_references_from_source(
        path.read_text(encoding="utf-8"),
        package=containing_package(path),
    )


def imported_modules(path: Path) -> set[str]:
    modules: set[str] = set()
    for reference in import_references(path):
        modules.add(reference.module)
        if reference.imported_name is not None:
            modules.add(f"{reference.module}.{reference.imported_name}")
    return modules


def project_import_violations(
    path: Path,
    allowed: dict[str, frozenset[str]],
) -> tuple[ImportReference, ...]:
    return project_import_violations_from_source(
        path.read_text(encoding="utf-8"),
        package=containing_package(path),
        allowed=allowed,
    )


def matches_prefix(module: str, prefix: str) -> bool:
    return module == prefix or module.startswith(f"{prefix}.")


def _attribute_name(node: ast.expr) -> str | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    return ".".join(reversed(parts))


def _nested_import_time_bodies(statement: ast.stmt) -> tuple[list[ast.stmt], ...]:
    if isinstance(statement, ast.If):
        return (statement.body, statement.orelse)
    if isinstance(statement, (ast.For, ast.AsyncFor, ast.While)):
        return (statement.body, statement.orelse)
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        return (statement.body,)
    if isinstance(statement, (ast.Try, ast.TryStar)):
        return (
            statement.body,
            *(handler.body for handler in statement.handlers),
            statement.orelse,
            statement.finalbody,
        )
    if isinstance(statement, ast.Match):
        return tuple(case.body for case in statement.cases)
    if isinstance(statement, ast.ClassDef):
        return (statement.body,)
    return ()


def _import_time_statements(statements: list[ast.stmt]) -> list[ast.stmt]:
    visible: list[ast.stmt] = []
    for statement in statements:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            visible.append(statement)
            continue
        visible.append(statement)
        for body in _nested_import_time_bodies(statement):
            visible.extend(_import_time_statements(body))
    return visible


def _import_time_expressions(statement: ast.stmt) -> tuple[ast.AST, ...]:
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return (
            *statement.decorator_list,
            *statement.args.defaults,
            *(default for default in statement.args.kw_defaults if default is not None),
        )
    if isinstance(statement, ast.ClassDef):
        return (
            *statement.decorator_list,
            *statement.bases,
            *(keyword.value for keyword in statement.keywords),
        )
    if isinstance(statement, ast.If):
        return (statement.test,)
    if isinstance(statement, (ast.For, ast.AsyncFor)):
        return (statement.target, statement.iter)
    if isinstance(statement, ast.While):
        return (statement.test,)
    if isinstance(statement, (ast.With, ast.AsyncWith)):
        return tuple(
            expression
            for item in statement.items
            for expression in (item.context_expr, item.optional_vars)
            if expression is not None
        )
    if isinstance(statement, (ast.Try, ast.TryStar)):
        return tuple(
            handler.type for handler in statement.handlers if handler.type is not None
        )
    if isinstance(statement, ast.Match):
        return (
            statement.subject,
            *(case.guard for case in statement.cases if case.guard is not None),
        )
    if isinstance(
        statement,
        (
            ast.Assign,
            ast.AnnAssign,
            ast.AugAssign,
            ast.Expr,
            ast.Assert,
            ast.Raise,
            ast.Delete,
        ),
    ):
        return (statement,)
    return ()


class _EagerCallVisitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.calls: list[ast.Call] = []

    def visit_Call(self, node: ast.Call) -> None:
        self.calls.append(node)
        self.generic_visit(node)
        if isinstance(node.func, ast.Lambda):
            self.visit(node.func.body)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        for default in node.args.defaults:
            self.visit(default)
        for keyword_default in node.args.kw_defaults:
            if keyword_default is not None:
                self.visit(keyword_default)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        if node.generators:
            self.visit(node.generators[0].iter)


def _eager_calls(node: ast.AST) -> tuple[ast.Call, ...]:
    visitor = _EagerCallVisitor()
    visitor.visit(node)
    return tuple(visitor.calls)


def top_level_call_references_from_source(
    source: str,
    *,
    package: str | None = None,
) -> set[str]:
    tree = ast.parse(source)
    aliases: dict[str, str] = {}
    statements = _import_time_statements(tree.body)
    for statement in statements:
        if isinstance(statement, ast.Import):
            for alias in statement.names:
                if alias.asname is not None:
                    aliases[alias.asname] = alias.name
                else:
                    root = alias.name.split(".")[0]
                    aliases[root] = root
        elif isinstance(statement, ast.ImportFrom):
            module = resolve_import_from_module(
                statement.module,
                level=statement.level,
                package=package,
            )
            if module is None:
                continue
            for alias in statement.names:
                local = alias.asname or alias.name
                aliases[local] = f"{module}.{alias.name}"

    references: set[str] = set()
    for statement in statements:
        for expression in _import_time_expressions(statement):
            for descendant in _eager_calls(expression):
                name = _attribute_name(descendant.func)
                if name is None:
                    continue
                root, separator, remainder = name.partition(".")
                resolved_root = aliases.get(root, root)
                references.add(
                    f"{resolved_root}.{remainder}" if separator else resolved_root
                )
    return references
