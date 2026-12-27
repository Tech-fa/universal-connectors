"""Walk connector packages and report imports that break isolation."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_CONNECTORS_DIR = BACKEND_DIR / "app" / "connectors"
FAKE_CONNECTORS_DIR = BACKEND_DIR / "tests" / "fakes" / "connectors"

# Core files that live beside the connector packages. Any other module there is a connector.
CORE_CONNECTOR_MODULES = frozenset({"__init__", "base", "connection", "mount", "registry"})

# Import roots that belong to this project. Everything else is a third-party or stdlib package.
# "backend" is included because the repository root on sys.path makes backend.app importable.
PROJECT_ROOTS = frozenset({"app", "backend", "fakes", "tests"})

# "from <container> import name" names the imported module in the alias.
CONTAINERS = frozenset(
    {
        "app",
        "app.connectors",
        "backend",
        "backend.app",
        "backend.app.connectors",
        "fakes",
        "fakes.connectors",
        "tests",
        "tests.fakes",
        "tests.fakes.connectors",
    }
)


@dataclass(frozen=True)
class IsolationViolation:
    path: Path
    imported: str

    def message(self) -> str:
        return f"{self.path}: forbidden import {self.imported}"


def lint_connector_tree(connectors_root: Path) -> list[IsolationViolation]:
    """Return isolation violations under a directory of connectors.

    A fixture tree is read as if it were ``app/connectors``.
    """

    container = "fakes.connectors" if connectors_root == FAKE_CONNECTORS_DIR else "app.connectors"
    violations: list[IsolationViolation] = []
    for connector in _connectors(connectors_root):
        allowed: tuple[str, ...] = ("app.kit", f"{container}.{connector.stem}")
        if container == "fakes.connectors":
            allowed += (f"tests.{container}.{connector.stem}",)
        files = sorted(connector.rglob("*.py")) if connector.is_dir() else [connector]
        for path in files:
            package = [*container.split("."), *path.parent.relative_to(connectors_root).parts]
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            violations.extend(
                IsolationViolation(path=path, imported=imported)
                for node in ast.walk(tree)
                for imported in _imported_modules(node, package)
                if _is_forbidden(imported, allowed)
            )
    return violations


def lint_real_connectors() -> list[IsolationViolation]:
    return [*lint_connector_tree(APP_CONNECTORS_DIR), *lint_connector_tree(FAKE_CONNECTORS_DIR)]


def format_violations(violations: list[IsolationViolation]) -> str:
    return "\n".join(violation.message() for violation in violations)


def _connectors(connectors_root: Path) -> list[Path]:
    """Connector packages, plus connectors written as a single module."""

    return [
        child
        for child in sorted(connectors_root.iterdir())
        if child.stem not in CORE_CONNECTOR_MODULES
        and (child.suffix == ".py" or (child.is_dir() and any(child.rglob("*.py"))))
    ]


def _imported_modules(node: ast.AST, package: list[str]) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        if node.level:
            # level 1 stays in the current package; each extra level walks up one parent.
            base = package[: max(len(package) - (node.level - 1), 0)]
            module = ".".join([*base, module] if module else base)
        if module.removeprefix("backend.") in CONTAINERS:
            return [f"{module}.{alias.name}" for alias in node.names]
        return [module]
    return []


def _is_forbidden(imported: str, allowed: tuple[str, ...]) -> bool:
    # The app is also importable as backend.app when the repository root is on the path.
    name = imported.removeprefix("backend.")
    if any(name == module or name.startswith(f"{module}.") for module in allowed):
        return False
    return name.split(".", 1)[0] in PROJECT_ROOTS
