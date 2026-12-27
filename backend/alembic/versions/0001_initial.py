"""initial

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

revision: str = "0001_initial"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""


def downgrade() -> None:
    """Downgrade schema."""
