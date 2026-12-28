"""integration status history

Revision ID: 0012_integration_status_history
Revises: 0011_integration_fields
Create Date: 2026-12-28 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012_integration_status_history"
down_revision: Union[str, Sequence[str], None] = "0011_integration_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "integration_status_history",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("old_status", sa.String(length=32), nullable=True),
        sa.Column("new_status", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("fix_hint", sa.Text(), nullable=True),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["integration_id"], ["integrations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_integration_status_history_integration_id_changed_at",
        "integration_status_history",
        ["integration_id", "changed_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_integration_status_history_integration_id_changed_at",
        table_name="integration_status_history",
    )
    op.drop_table("integration_status_history")
