"""api_call_log

Revision ID: 0009_api_call_log
Revises: 0008_integration_secrets
Create Date: 2026-12-28 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_api_call_log"
down_revision: Union[str, Sequence[str], None] = "0008_integration_secrets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "api_call_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("key_id", sa.Uuid(), nullable=True),
        sa.Column("integration_id", sa.Uuid(), nullable=True),
        sa.Column("method", sa.String(length=16), nullable=False),
        sa.Column("path", sa.Text(), nullable=False),
        sa.Column("status", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_api_call_log_time", "api_call_log", ["time"])
    op.create_index("ix_api_call_log_key_id_time", "api_call_log", ["key_id", "time"])
    op.create_index(
        "ix_api_call_log_integration_id_time", "api_call_log", ["integration_id", "time"]
    )


def downgrade() -> None:
    op.drop_table("api_call_log")
