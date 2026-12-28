"""one active sync run per job

Revision ID: 0014_one_active_sync_run
Revises: 0013_sync_runs_and_state
Create Date: 2026-12-28 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014_one_active_sync_run"
down_revision: Union[str, Sequence[str], None] = "0013_sync_runs_and_state"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "uq_sync_runs_one_active",
        "sync_runs",
        ["integration_id", "job_type"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )


def downgrade() -> None:
    op.drop_index("uq_sync_runs_one_active", table_name="sync_runs")
