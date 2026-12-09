"""Telephony tables (M13): the provider's side of a phone call, owned by this module."""

from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class TelephonyCall(Base):
    """One placed phone call. The token that Exotel must present is stored hashed only."""

    __tablename__ = "telephony_calls"

    session_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16))  # EXOTEL
    call_sid: Mapped[str | None] = mapped_column(String(64), unique=True)
    token_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(24))  # last status reported by the provider
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class TelephonyEvent(Base):
    """Each status the provider reported, once: a repeated webhook changes nothing (dedupe)."""

    __tablename__ = "telephony_events"
    __table_args__ = (UniqueConstraint("session_id", "status", name="uq_telephony_event"),)

    event_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(24))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
