"""order complaints, a disputed marker on orders, and a count of abusive turns

Revision ID: c4f1a8d36e92
Revises: b7d2e9a41c58
Create Date: 2026-12-13 20:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c4f1a8d36e92"
down_revision: str | None = "b7d2e9a41c58"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "conversations",
        sa.Column("abusive_turns", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("orders", sa.Column("complaint_status", sa.String(length=16), nullable=True))
    op.create_table(
        "order_complaints",
        sa.Column("complaint_id", sa.String(length=32), nullable=False),
        sa.Column("retailer_id", sa.String(length=16), nullable=False),
        sa.Column("order_id", sa.String(length=32), nullable=True),
        sa.Column("call_session_id", sa.String(length=64), nullable=False),
        sa.Column("issue_type", sa.String(length=32), nullable=False),
        sa.Column("items", sa.JSON(), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id"], ["orders.order_id"], name=op.f("fk_order_complaints_order_id_orders")
        ),
        sa.PrimaryKeyConstraint("complaint_id", name=op.f("pk_order_complaints")),
    )
    op.create_index(
        op.f("ix_order_complaints_retailer_id"), "order_complaints", ["retailer_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_order_complaints_retailer_id"), table_name="order_complaints")
    op.drop_table("order_complaints")
    op.drop_column("orders", "complaint_status")
    op.drop_column("conversations", "abusive_turns")
