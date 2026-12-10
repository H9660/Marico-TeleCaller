"""Which sessions ran over voice: read by reporting to split cost (M14)."""

import pytest

from app.voice.models import VoiceTurn
from app.voice.service import voice_sessions

pytestmark = pytest.mark.db


def test_only_sessions_with_voice_timings_are_voice(db_session, fixed_clock):
    for n, sid in enumerate(["S_VOICE", "S_VOICE", "S_OTHER"]):
        db_session.add(
            VoiceTurn(
                id=f"VT{n}", session_id=sid, transport="BROWSER", created_at=fixed_clock.now()
            )
        )
    db_session.flush()
    assert voice_sessions(db_session, {"S_VOICE", "S_TEXT"}) == {"S_VOICE"}
    assert voice_sessions(db_session, set()) == set()
