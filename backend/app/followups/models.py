"""Follow-up tables, owned by the followups module: callbacks, escalations, market insights.

Session and job references are plain IDs (no foreign keys): the followups module must not
depend on campaign tables directly. The campaigns service validates them.
"""

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Callback(Base):
    __tablename__ = "callbacks"

    callback_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    session_id: Mapped[str] = mapped_column(String(32))
    job_id: Mapped[str] = mapped_column(String(32))
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))  # resolved, IST
    reason: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(String(16))  # SCHEDULED | CANCELLED
    note: Mapped[str | None] = mapped_column(String(160))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Escalation(Base):
    __tablename__ = "escalations"

    escalation_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    session_id: Mapped[str] = mapped_column(String(32))
    reason_code: Mapped[str] = mapped_column(String(48))
    summary: Mapped[str] = mapped_column(Text)  # neutral wording, never abusive text (NFR-50)
    status: Mapped[str] = mapped_column(String(16))  # CREATED
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class MarketInsight(Base):
    __tablename__ = "market_insights"

    insight_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    session_id: Mapped[str] = mapped_column(String(32))
    category: Mapped[str] = mapped_column(String(48))
    note: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
