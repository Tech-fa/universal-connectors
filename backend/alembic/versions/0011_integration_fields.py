"""integration fields

Revision ID: 0011_integration_fields
Revises: 0010_idempotency_keys
Create Date: 2026-12-28 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_integration_fields"
down_revision: Union[str, Sequence[str], None] = "0010_idempotency_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "integrations",
        sa.Column("name", sa.String(length=255), nullable=False, server_default=""),
    )
    op.add_column(
        "integrations",
        sa.Column("last_sync_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("integrations", sa.Column("last_error", sa.Text(), nullable=True))
    op.execute(sa.text("UPDATE integrations SET name = connector_slug WHERE name = ''"))


def downgrade() -> None:
    op.drop_column("integrations", "last_error")
    op.drop_column("integrations", "last_sync_at")
    op.drop_column("integrations", "name")
