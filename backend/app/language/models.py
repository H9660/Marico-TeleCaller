"""Language tables, owned by the language module (plan M10, ADR-015).

`call_languages` is the per-call language state; `language_events` records every switch and
every answer to "Hindi or English?" (plan D-8). Neither holds what the retailer said.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class CallLanguage(Base):
    __tablename__ = "call_languages"

    session_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    preferred: Mapped[str] = mapped_column(String(32))  # workbook value, e.g. "Hindi"
    current: Mapped[str] = mapped_column(String(32))
    previous: Mapped[str | None] = mapped_column(String(32))
    detected: Mapped[str | None] = mapped_column(String(32))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    streak_language: Mapped[str | None] = mapped_column(String(32))
    streak: Mapped[int] = mapped_column(Integer, default=0)
    awaiting_choice: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class LanguageEvent(Base):
    __tablename__ = "language_events"

    event_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    turn_no: Mapped[int] = mapped_column(Integer)
    from_language: Mapped[str] = mapped_column(String(32))
    to_language: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(String(16))  # EXPLICIT | IMPLICIT | CHOICE
    source: Mapped[str] = mapped_column(String(16))  # REQUEST | ASR | TEXT | MODEL
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
