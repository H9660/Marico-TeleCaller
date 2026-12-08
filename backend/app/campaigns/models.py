"""Campaign tables, owned by the campaigns module (ADR-003, ADR-009, NFR-45).

Jobs are the durable queue: a job lives in Postgres until it is finished, so a restarted
worker can pick it up again (NFR-45). Attempts are numbered per retailer under a unique
constraint, so the attempt limit holds even with several workers (ADR-003).
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = (
        CheckConstraint("window_end > window_start", name="window_ordered"),
        CheckConstraint("max_concurrent_calls >= 1", name="concurrency_positive"),
    )

    campaign_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16))
    window_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    max_concurrent_calls: Mapped[int] = mapped_column(Integer)
    window_override: Mapped[bool] = mapped_column(Boolean, default=False)
    retailer_ids: Mapped[list[str]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CallJob(Base):
    __tablename__ = "call_jobs"
    __table_args__ = (CheckConstraint("priority >= 0", name="priority_non_negative"),)

    job_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    campaign_id: Mapped[str | None] = mapped_column(ForeignKey("campaigns.campaign_id"), index=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    job_type: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    priority: Mapped[Decimal] = mapped_column(Numeric(12, 4))
    retailer_due: Mapped[bool] = mapped_column(Boolean, default=False)
    lease_owner: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_id: Mapped[str | None] = mapped_column(String(32))
    note: Mapped[str | None] = mapped_column(String(128))  # e.g. cancel reason
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class CallAttempt(Base):
    __tablename__ = "call_attempts"
    __table_args__ = (
        UniqueConstraint("retailer_id", "attempt_no", name="uq_call_attempt_number"),
        CheckConstraint("attempt_no >= 1", name="attempt_number_positive"),
    )

    attempt_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    attempt_no: Mapped[int] = mapped_column(Integer)
    job_id: Mapped[str] = mapped_column(ForeignKey("call_jobs.job_id"))
    campaign_id: Mapped[str | None] = mapped_column(String(32))
    outcome: Mapped[str | None] = mapped_column(String(32))
    # Only outreach (first call and its retries) counts toward the attempt cap; callbacks
    # the retailer asked for do not (owner decision, M7).
    counts_toward_cap: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CallSession(Base):
    """The backend record of one conversation.

    The agent takes retailer identity from here (ADR-003).
    """

    __tablename__ = "call_sessions"

    session_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    attempt_id: Mapped[str] = mapped_column(ForeignKey("call_attempts.attempt_id"), unique=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    campaign_id: Mapped[str | None] = mapped_column(String(32))
    provider_call_id: Mapped[str | None] = mapped_column(String(64), unique=True)
    status: Mapped[str] = mapped_column(String(16))  # ACTIVE | ENDED
    outcome: Mapped[str | None] = mapped_column(String(32))
    summary: Mapped[str | None] = mapped_column(Text)
    order_id: Mapped[str | None] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
