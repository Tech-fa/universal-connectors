"""invites and session expiry

Revision ID: 0017_people
Revises: 0016_first_run
Create Date: 2026-12-29 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017_people"
down_revision: Union[str, Sequence[str], None] = "0016_first_run"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "invites",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("invited_by", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["invited_by"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
        sa.UniqueConstraint("token_hash"),
    )
    op.add_column("sessions", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    # Nobody is signed out by the upgrade itself.
    op.execute("UPDATE sessions SET expires_at = now() + interval '7 days'")
    op.alter_column("sessions", "expires_at", nullable=False)


def downgrade() -> None:
    op.drop_column("sessions", "expires_at")
    op.drop_table("invites")
