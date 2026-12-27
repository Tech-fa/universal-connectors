"""Walk connector packages and report imports that break isolation."""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
APP_CONNECTORS_DIR = BACKEND_DIR / "app" / "connectors"
FAKE_CONNECTORS_DIR = BACKEND_DIR / "tests" / "fakes" / "connectors"

CORE_CONNECTOR_MODULES = frozenset({"base", "connection", "registry"})

# Packages whose direct children are connectors. "" is the root of a fixture tree.
CONNECTOR_CONTAINERS = frozenset(
    {"", "app.connectors", "fakes.connectors", "tests.fakes.connectors"}
)


@dataclass(frozen=True)
class IsolationViolation:
    path: Path
    imported: str

    def message(self) -> str:
        return f"{self.path}: forbidden import {self.imported}"


def lint_connector_tree(connectors_root: Path) -> list[IsolationViolation]:
    """Return isolation violations under a directory of connector packages."""

    violations: list[IsolationViolation] = []
    packages = _connector_packages(connectors_root)
    sibling_names = {package.name for package in packages}
    for package in packages:
        own_modules = _own_module_names(package, connectors_root)
        for path in sorted(package.rglob("*.py")):
            violations.extend(
                _file_violations(
                    path,
                    package_name=package.name,
                    own_modules=own_modules,
                    sibling_names=sibling_names,
                    connectors_root=connectors_root,
                )
            )
    return violations


def lint_real_connectors() -> list[IsolationViolation]:
    violations = lint_connector_tree(APP_CONNECTORS_DIR)
    violations.extend(lint_connector_tree(FAKE_CONNECTORS_DIR))
    return violations


def format_violations(violations: list[IsolationViolation]) -> str:
    return "\n".join(violation.message() for violation in violations)


def _connector_packages(connectors_root: Path) -> list[Path]:
    if not connectors_root.is_dir():
        return []
    packages: list[Path] = []
    for child in sorted(connectors_root.iterdir()):
        if not child.is_dir() or child.name.startswith("_") or child.name == "__pycache__":
            continue
        if connectors_root == APP_CONNECTORS_DIR and child.name in CORE_CONNECTOR_MODULES:
            continue
        if (child / "__init__.py").is_file() or any(child.rglob("*.py")):
            packages.append(child)
    return packages


def _own_module_names(package: Path, connectors_root: Path) -> set[str]:
    names = {package.name}
    if connectors_root == APP_CONNECTORS_DIR:
        names.add(f"app.connectors.{package.name}")
    if connectors_root == FAKE_CONNECTORS_DIR:
        names.add(f"fakes.connectors.{package.name}")
        names.add(f"tests.fakes.connectors.{package.name}")
    return names


def _file_violations(
    path: Path,
    *,
    package_name: str,
    own_modules: set[str],
    sibling_names: set[str],
    connectors_root: Path,
) -> list[IsolationViolation]:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    package_parts = _package_parts(path, connectors_root)
    violations: list[IsolationViolation] = []
    for node in ast.walk(tree):
        for imported in _imported_modules(node, package_parts):
            if _is_forbidden(imported, own_modules, sibling_names, package_name):
                violations.append(IsolationViolation(path=path, imported=imported))
    return violations


def _package_parts(path: Path, connectors_root: Path) -> list[str]:
    relative = path.parent.relative_to(connectors_root)
    parts = [part for part in relative.parts if part != "."]
    if connectors_root == APP_CONNECTORS_DIR:
        return ["app", "connectors", *parts]
    if connectors_root == FAKE_CONNECTORS_DIR:
        return ["fakes", "connectors", *parts]
    return parts


def _imported_modules(node: ast.AST, package_parts: list[str]) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        module = _resolve_relative(node, package_parts) if node.level else node.module or ""
        if module in CONNECTOR_CONTAINERS:
            # "from .. import beta" names the connector in the alias, not the module.
            return [f"{module}.{alias.name}" if module else alias.name for alias in node.names]
        return [module]
    return []


def _resolve_relative(node: ast.ImportFrom, package_parts: list[str]) -> str:
    # level 1 stays in the current package; each extra level walks up one parent.
    keep = max(len(package_parts) - (node.level - 1), 0)
    base = package_parts[:keep]
    if node.module:
        return ".".join([*base, node.module]) if base else node.module
    return ".".join(base)


def _is_forbidden(
    imported: str,
    own_modules: set[str],
    sibling_names: set[str],
    package_name: str,
) -> bool:
    if not imported:
        return False
    if imported == "app.kit" or imported.startswith("app.kit."):
        return False
    if imported in own_modules or any(imported.startswith(f"{name}.") for name in own_modules):
        return False
    if imported == "app" or imported.startswith("app."):
        return True
    top = imported.split(".", 1)[0]
    if top in sibling_names and top != package_name:
        return True
    if imported.startswith("app.connectors."):
        rest = imported[len("app.connectors.") :]
        other = rest.split(".", 1)[0]
        if other and other != package_name and other not in CORE_CONNECTOR_MODULES:
            return True
        if other in CORE_CONNECTOR_MODULES:
            return True
    if imported.startswith("fakes.connectors.") or imported.startswith("tests.fakes.connectors."):
        prefix = (
            "tests.fakes.connectors."
            if imported.startswith("tests.fakes.connectors.")
            else "fakes.connectors."
        )
        other = imported[len(prefix) :].split(".", 1)[0]
        if other and other != package_name:
            return True
    return False
