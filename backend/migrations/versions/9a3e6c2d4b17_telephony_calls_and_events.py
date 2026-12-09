"""telephony calls and events (M13: Exotel phone calls)

Revision ID: 9a3e6c2d4b17
Revises: 5c1f0a7e2b93
Create Date: 2026-12-10 12:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9a3e6c2d4b17"
down_revision: str | None = "5c1f0a7e2b93"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "telephony_calls",
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("call_sid", sa.String(length=64), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("session_id"),
        sa.UniqueConstraint("call_sid"),
    )
    op.create_table(
        "telephony_events",
        sa.Column("event_id", sa.String(length=40), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("event_id"),
        sa.UniqueConstraint("session_id", "status", name="uq_telephony_event"),
    )
    op.create_index(
        op.f("ix_telephony_events_session_id"), "telephony_events", ["session_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_telephony_events_session_id"), table_name="telephony_events")
    op.drop_table("telephony_events")
    op.drop_table("telephony_calls")
