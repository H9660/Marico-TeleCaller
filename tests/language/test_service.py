"""M10: the language service against the database (state and switch records)."""

import pytest
from sqlalchemy import select

from app.core.clock import FixedClock
from app.core.errors import AppError
from app.language import service as language
from app.language.manager import SpeechLanguage
from app.language.models import CallLanguage, LanguageEvent
from tests.conftest import PINNED_NOW

pytestmark = pytest.mark.db

CLOCK = FixedClock(PINNED_NOW)


def test_a_call_starts_in_the_preferred_language(db_session):
    view = language.start_call(db_session, CLOCK, "SESSION_A", "Tamil")
    assert (view.preferred, view.current, view.awaiting_choice) == ("Tamil", "Tamil", False)
    assert language.get_language(db_session, "SESSION_A") == view


def test_start_is_idempotent(db_session):
    first = language.start_call(db_session, CLOCK, "SESSION_A", "Hindi")
    again = language.start_call(db_session, CLOCK, "SESSION_A", "Tamil")
    assert again == first
    count = db_session.scalars(select(CallLanguage).where(CallLanguage.session_id == "SESSION_A"))
    assert len(count.all()) == 1


def test_an_assamese_call_starts_in_hindi_awaiting_the_choice(db_session):
    view = language.start_call(db_session, CLOCK, "SESSION_A", "Assamese")
    assert (view.current, view.awaiting_choice) == ("Hindi", True)


def test_a_language_outside_the_map_gets_the_d8_fallback(db_session):
    view = language.start_call(db_session, CLOCK, "SESSION_A", "Punjabi")
    assert (view.preferred, view.current, view.awaiting_choice) == ("Punjabi", "Hindi", True)


def test_a_turn_before_the_call_started_is_refused(db_session):
    with pytest.raises(AppError) as error:
        language.observe_turn(db_session, CLOCK, "SESSION_NONE", 1, "Haan ji")
    assert error.value.code == "LANGUAGE_NOT_STARTED"


def test_the_run_of_turns_survives_between_requests(db_session):
    """The implicit switch counts turns across separate calls to the service (NFR-46)."""
    language.start_call(db_session, CLOCK, "SESSION_A", "Hindi")
    english = SpeechLanguage("en-IN", 0.93)
    first = language.observe_turn(db_session, CLOCK, "SESSION_A", 1, "x", speech=english)
    db_session.expire_all()
    second = language.observe_turn(db_session, CLOCK, "SESSION_A", 2, "x", speech=english)
    assert first.changed_from is None and first.language.current == "Hindi"
    assert second.changed_from == "Hindi" and second.language.current == "English"
    assert second.reason == "IMPLICIT" and second.source == "ASR"


def test_every_switch_and_choice_is_recorded_without_the_words(db_session):
    language.start_call(db_session, CLOCK, "SESSION_A", "Assamese")
    language.observe_turn(db_session, CLOCK, "SESSION_A", 1, "Haan ji, Hindi theek hai")
    language.observe_turn(db_session, CLOCK, "SESSION_A", 2, "Achha, English mein bolo")
    language.observe_turn(db_session, CLOCK, "SESSION_A", 3, "ok")
    events = language.list_events(db_session, "SESSION_A")
    assert [(e.turn_no, e.from_language, e.to_language, e.reason) for e in events] == [
        (1, "Hindi", "Hindi", "CHOICE"),
        (2, "Hindi", "English", "EXPLICIT"),
    ]
    stored = db_session.scalars(select(LanguageEvent)).all()
    for row in stored:  # nothing the retailer said is kept
        assert "theek" not in str(vars(row)) and "bolo" not in str(vars(row))


def test_an_unsupported_request_is_reported_and_not_recorded(db_session):
    language.start_call(db_session, CLOCK, "SESSION_A", "Hindi")
    turn = language.observe_turn(db_session, CLOCK, "SESSION_A", 1, "Assamese mein bolo")
    assert turn.unsupported == "Assamese" and turn.language.current == "Hindi"
    assert language.list_events(db_session, "SESSION_A") == []
