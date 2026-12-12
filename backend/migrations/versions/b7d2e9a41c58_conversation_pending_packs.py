"""conversation pending packs (a box or carton quantity whose pieces per box are not yet known)

Revision ID: b7d2e9a41c58
Revises: 9a3e6c2d4b17
Create Date: 2026-12-12 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b7d2e9a41c58"
down_revision: str | None = "9a3e6c2d4b17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("pending_packs", sa.Text(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("conversations", "pending_packs")
