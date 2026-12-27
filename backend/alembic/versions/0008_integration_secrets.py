"""integration secrets

Revision ID: 0008_integration_secrets
Revises: 0007_integration_status
Create Date: 2026-12-27 00:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008_integration_secrets"
down_revision: Union[str, Sequence[str], None] = "0007_integration_status"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "integration_data_keys",
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("wrapped_key", sa.LargeBinary(), nullable=False),
        sa.Column("master_key_fingerprint", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(["integration_id"], ["integrations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("integration_id"),
    )
    op.create_table(
        "integration_secrets",
        sa.Column("integration_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(["integration_id"], ["integrations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("integration_id", "name"),
    )
    from app.vault import encrypt_existing_plaintext

    encrypt_existing_plaintext(op.get_bind())


def downgrade() -> None:
    from app.vault import restore_plaintext_secrets

    restore_plaintext_secrets(op.get_bind())
    op.drop_table("integration_secrets")
    op.drop_table("integration_data_keys")
