"""conversation fallback streak (M12: hand the call to a person after repeated model failures)

Revision ID: 5c1f0a7e2b93
Revises: d8ee8747125b
Create Date: 2026-12-10 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "5c1f0a7e2b93"
down_revision: str | None = "d8ee8747125b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("fallback_streak", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("conversations", "fallback_streak")
