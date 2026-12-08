"""Voice tables, owned by the voice module (plan M11, NFR-02). Timings only, never text."""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class VoiceTurn(Base):
    """Per-stage latency of one voice turn, in milliseconds (None where a stage did not run)."""

    __tablename__ = "voice_turns"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    turn_no: Mapped[int | None] = mapped_column(Integer)
    transport: Mapped[str] = mapped_column(String(16))  # BROWSER | EXOTEL | FAKE
    opening: Mapped[bool] = mapped_column(Boolean, default=False)
    stt_final_ms: Mapped[int | None] = mapped_column(Integer)
    reply_first_ms: Mapped[int | None] = mapped_column(Integer)
    model_ms: Mapped[int | None] = mapped_column(Integer)
    tool_ms: Mapped[int | None] = mapped_column(Integer)
    tts_first_audio_ms: Mapped[int | None] = mapped_column(Integer)
    first_audio_out_ms: Mapped[int | None] = mapped_column(Integer)
    interrupted: Mapped[bool] = mapped_column(Boolean, default=False)
    barge_in_stop_ms: Mapped[int | None] = mapped_column(Integer)
    sentences: Mapped[int] = mapped_column(Integer, default=0)
    sentences_heard: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
