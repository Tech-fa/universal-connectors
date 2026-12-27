"""integration status

Revision ID: 0007_integration_status
Revises: 0006_records
Create Date: 2026-12-27 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0007_integration_status"
down_revision: Union[str, Sequence[str], None] = "0006_records"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "integrations",
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="active",
        ),
    )


def downgrade() -> None:
    op.drop_column("integrations", "status")
