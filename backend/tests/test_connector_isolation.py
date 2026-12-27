from __future__ import annotations

from pathlib import Path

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
