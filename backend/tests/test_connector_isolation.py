from __future__ import annotations

from pathlib import Path

import pytest

from connector_isolation import (
    format_violations,
    lint_connector_tree,
    lint_real_connectors,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "connector_isolation"


def test_real_connectors_clean() -> None:
    violations = lint_real_connectors()
    assert violations == [], format_violations(violations)


def test_lint_catches_violations() -> None:
    db_root = FIXTURES / "imports_app_db"
    db_violations = lint_connector_tree(db_root)
    assert db_violations, "lint must fail when a connector imports app.db"
    db_message = format_violations(db_violations)
    db_file = db_root / "demo" / "__init__.py"
    assert str(db_file) in db_message
    assert "app.db" in db_message

    other_root = FIXTURES / "imports_other_connector"
    other_violations = lint_connector_tree(other_root)
    assert other_violations, "lint must fail when a connector imports another connector"
    other_message = format_violations(other_violations)
    other_file = other_root / "alpha" / "__init__.py"
    assert str(other_file) in other_message
    assert "beta" in other_message or "app.connectors.beta" in other_message


@pytest.mark.parametrize(
    ("statement", "imported"),
    [
        ("from .. import beta", "app.connectors.beta"),
        ("from ..beta import thing", "app.connectors.beta"),
        ("from app.connectors import beta", "app.connectors.beta"),
        ("from fakes.connectors import beta", "fakes.connectors.beta"),
        ("from app import db", "app.db"),
        ("from app import kit, db", "app.db"),
        ("from ... import db", "app.db"),
        ("from ..registry import CONNECTORS", "app.connectors.registry"),
        ("from fakes import connectors", "fakes.connectors"),
        ("import backend.app.db", "backend.app.db"),
        ("from backend.app.connectors import beta", "backend.app.connectors.beta"),
        ("import backend", "backend"),
        ("from backend import app", "backend.app"),
        ("import app.kitchen", "app.kitchen"),
    ],
)
def test_lint_catches_import_forms(tmp_path: Path, statement: str, imported: str) -> None:
    offender = _write_connectors(tmp_path, statement)
    violations = lint_connector_tree(tmp_path)
    assert [(item.path, item.imported) for item in violations] == [(offender, imported)]


@pytest.mark.parametrize(
    "statement",
    [
        "from app.kit import http",
        "from app import kit",
        "from ... import kit",
        "from backend.app.kit import http",
        "from backend.app import kit",
        "import backend.app.kit",
        "from . import client",
        "from .client import fetch",
        "from app.connectors.alpha import client",
        "import json",
        # A provider SDK may share its name with another connector.
        "import beta",
    ],
)
def test_lint_allows_kit_and_own_package(tmp_path: Path, statement: str) -> None:
    _write_connectors(tmp_path, statement)
    assert lint_connector_tree(tmp_path) == []


def test_lint_covers_single_module_connectors(tmp_path: Path) -> None:
    offender = tmp_path / "gamma.py"
    offender.write_text("import app.db\n", encoding="utf-8")
    violations = lint_connector_tree(tmp_path)
    assert [(item.path, item.imported) for item in violations] == [(offender, "app.db")]


def _write_connectors(root: Path, statement: str) -> Path:
    for name in ("alpha", "beta"):
        (root / name).mkdir()
        (root / name / "__init__.py").write_text("", encoding="utf-8")
    path = root / "alpha" / "__init__.py"
    path.write_text(f"{statement}\n", encoding="utf-8")
    return path
