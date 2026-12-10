"""Read-only view of voice turn timings for call traces (M14). Timings only, no audio or text."""

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.voice.models import VoiceTurn


class VoiceTiming(BaseModel):
    model_config = ConfigDict(frozen=True)

    turn_no: int | None
    transport: str
    opening: bool
    stt_final_ms: int | None
    model_ms: int | None
    tool_ms: int | None
    first_audio_out_ms: int | None
    interrupted: bool
    barge_in_stop_ms: int | None


def voice_sessions(session: Session, session_ids: set[str]) -> set[str]:
    """The sessions that ran over voice (browser or phone): only voice calls record timings.
    A session not returned was a text call (M14 cost split)."""
    if not session_ids:
        return set()
    return set(
        session.scalars(
            select(VoiceTurn.session_id).where(VoiceTurn.session_id.in_(session_ids)).distinct()
        )
    )


def turn_timings(session: Session, session_id: str) -> list[VoiceTiming]:
    rows = session.scalars(
        select(VoiceTurn).where(VoiceTurn.session_id == session_id).order_by(VoiceTurn.created_at)
    )
    return [
        VoiceTiming(
            turn_no=r.turn_no,
            transport=r.transport,
            opening=r.opening,
            stt_final_ms=r.stt_final_ms,
            model_ms=r.model_ms,
            tool_ms=r.tool_ms,
            first_audio_out_ms=r.first_audio_out_ms,
            interrupted=r.interrupted,
            barge_in_stop_ms=r.barge_in_stop_ms,
        )
        for r in rows
    ]
