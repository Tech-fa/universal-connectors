"""records and resource_schemas

Revision ID: 0006_records
Revises: 0005_api_keys
Create Date: 2026-12-27 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_records"
down_revision: Union[str, Sequence[str], None] = "0005_api_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION uc_immutable_timestamptz(value text)
        RETURNS timestamptz
        LANGUAGE sql
        IMMUTABLE
        PARALLEL SAFE
        AS $$ SELECT value::timestamptz $$
        """
    )
    op.create_table(
        "records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("resource_type", sa.String(length=255), nullable=False),
        sa.Column("external_id", sa.String(length=512), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("provider_updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["integration_id"], ["integrations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "integration_id",
            "resource_type",
            "external_id",
            name="uq_records_integration_resource_external",
        ),
    )
    op.create_table(
        "resource_schemas",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("connector_slug", sa.String(length=255), nullable=False),
        sa.Column("resource_type", sa.String(length=255), nullable=False),
        sa.Column("json_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("filterable_fields", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "connector_slug",
            "resource_type",
            name="uq_resource_schemas_connector_resource",
        ),
    )


def downgrade() -> None:
    op.drop_table("resource_schemas")
    op.drop_table("records")
    op.execute("DROP FUNCTION IF EXISTS uc_immutable_timestamptz(text)")
