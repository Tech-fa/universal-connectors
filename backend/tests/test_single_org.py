from __future__ import annotations

import re
import subprocess

import psycopg

from conftest import BACKEND_DIR, CONNECTORS_BIN, REPO_ROOT, reset_database, settings_environ

README = REPO_ROOT / "README.md"
ORG_TABLE = re.compile(r"(^|_)(organizations?|tenants?)(_|$)", re.IGNORECASE)
SINGLE_ORG = "One install serves one organization."
EVERY_ADMIN = "Every signed-in person sees every integration."


def test_readme_states_the_single_organization_limit() -> None:
    text = README.read_text(encoding="utf-8")
    assert SINGLE_ORG in text
    assert EVERY_ADMIN in text


def test_database_has_no_organization_or_tenant_table(postgres_database: str) -> None:
    reset_database(postgres_database)
    env = settings_environ()
    env["DATABASE_URL"] = postgres_database
    migrated = subprocess.run(
        [str(CONNECTORS_BIN), "migrate"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
    )
    assert migrated.returncode == 0, migrated.stdout + migrated.stderr

    with psycopg.connect(postgres_database) as connection:
        rows = connection.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
        ).fetchall()
    tables = [row[0] for row in rows]
    matching = [name for name in tables if ORG_TABLE.search(name)]
    assert matching == [], f"organization or tenant tables: {matching}"
    assert tables, "migrations must create the install tables"
