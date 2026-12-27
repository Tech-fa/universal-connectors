from __future__ import annotations

import json
import re
import tomllib

import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

from conftest import BACKEND_DIR, FRONTEND_DIR


def python_project() -> dict[str, object]:
    project = tomllib.loads((BACKEND_DIR / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert isinstance(project, dict)
    return project


def python_requirements() -> dict[str, SpecifierSet]:
    dependencies = python_project()["dependencies"]
    assert isinstance(dependencies, list)
    requirements = [Requirement(line) for line in dependencies]
    return {requirement.name.lower(): requirement.specifier for requirement in requirements}


def node_requirements() -> dict[str, str]:
    package = json.loads((FRONTEND_DIR / "package.json").read_text(encoding="utf-8"))
    return {**package["dependencies"], **package["devDependencies"]}


def test_python_is_3_12_or_newer() -> None:
    supported = SpecifierSet(str(python_project()["requires-python"]))
    assert "3.11.99" not in supported
    assert "3.12.0" in supported


@pytest.mark.parametrize("name", ["fastapi", "alembic"])
def test_backend_dependency_is_declared(name: str) -> None:
    assert name in python_requirements()


@pytest.mark.parametrize("name", ["pydantic", "sqlalchemy"])
def test_backend_dependency_is_major_version_2(name: str) -> None:
    specifier = python_requirements()[name]
    assert "1.99.0" not in specifier
    assert "2.99.0" in specifier
    assert "3.0.0" not in specifier


def test_vue_is_major_version_3() -> None:
    assert re.match(r"[\^~]?3\.", node_requirements()["vue"])


@pytest.mark.parametrize("name", ["typescript", "vite"])
def test_frontend_dependency_is_declared(name: str) -> None:
    assert name in node_requirements()
