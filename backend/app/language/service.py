"""Language service: the LanguageManager for live calls (plan M10, ADR-015).

`start_call` sets the call's language from the retailer's preferred language (or the D-8
fallback); `observe_turn` applies the switching policy (manager.py) to one retailer turn and
records every switch. The current language goes to the LLM prompt and, from M11, the TTS
voice. The retailer's words are read but never stored here.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import AppError
from app.core.ids import IdPrefix, new_id
from app.language.codes import LANGUAGE_CODES
from app.language.manager import (
    Classifier,
    Decision,
    LanguageState,
    Source,
    SpeechLanguage,
    follow,
    initial_state,
    observe,
    request,
)
from app.language.models import CallLanguage, LanguageEvent
from app.language.schemas import LanguageEventView, LanguageTurn, LanguageView


def _view(row: CallLanguage) -> LanguageView:
    return LanguageView(
        preferred=row.preferred,
        current=row.current,
        previous=row.previous,
        detected=row.detected,
        confidence=row.confidence,
        awaiting_choice=row.awaiting_choice,
    )


def _state(row: CallLanguage) -> LanguageState:
    return LanguageState(
        preferred=row.preferred,
        current=row.current,
        previous=row.previous,
        detected=row.detected,
        confidence=row.confidence,
        streak_language=row.streak_language,
        streak=row.streak,
        awaiting_choice=row.awaiting_choice,
    )


def _row(session: Session, session_id: str, *, lock: bool = False) -> CallLanguage:
    query = select(CallLanguage).where(CallLanguage.session_id == session_id)
    row = session.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise AppError(
            "LANGUAGE_NOT_STARTED", "The call's language has not been set.", http_status=409
        )
    return row


def start_call(
    session: Session, clock: Clock, session_id: str, preferred_language: str
) -> LanguageView:
    """Set the call's starting language. Idempotent: a started call is returned as is."""
    existing = session.get(CallLanguage, session_id)
    if existing is not None:
        return _view(existing)
    # A language that cannot be spoken, or one outside the map (ingestion refuses those),
    # gets the D-8 fallback: greet in Hindi, offer Hindi or English.
    state = initial_state(preferred_language)
    now = clock.now()
    row = CallLanguage(
        session_id=session_id,
        preferred=state.preferred,
        current=state.current,
        previous=None,
        detected=None,
        confidence=0.0,
        streak_language=None,
        streak=0,
        awaiting_choice=state.awaiting_choice,
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    session.flush()
    return _view(row)


def get_language(session: Session, session_id: str) -> LanguageView:
    return _view(_row(session, session_id))


def _apply(
    session: Session,
    clock: Clock,
    session_id: str,
    turn_no: int,
    row: CallLanguage,
    decision: Decision,
) -> LanguageTurn:
    state = decision.state
    row.current = state.current
    row.previous = state.previous
    row.detected = state.detected
    row.confidence = state.confidence
    row.streak_language = state.streak_language
    row.streak = state.streak
    row.awaiting_choice = state.awaiting_choice
    row.updated_at = clock.now()
    if decision.reason is not None:
        session.add(
            LanguageEvent(
                event_id=new_id(IdPrefix.LANGUAGE_EVENT),
                session_id=session_id,
                turn_no=turn_no,
                from_language=decision.changed_from or state.current,
                to_language=state.current,
                reason=decision.reason.value,
                source=(decision.source.value if decision.source else "TEXT"),
                created_at=clock.now(),
            )
        )
    session.flush()
    return LanguageTurn(
        language=_view(row),
        changed_from=decision.changed_from,
        reason=decision.reason.value if decision.reason else None,
        source=decision.source.value if decision.source else None,
        unsupported=decision.unsupported,
        heard=decision.heard,
        heard_confidence=decision.heard_confidence,
    )


def observe_turn(
    session: Session,
    clock: Clock,
    session_id: str,
    turn_no: int,
    text: str,
    *,
    speech: SpeechLanguage | None = None,
    classify: Classifier | None = None,
    implicit: bool = True,
) -> LanguageTurn:
    row = _row(session, session_id, lock=True)
    decision = observe(_state(row), text, speech=speech, classify=classify, implicit=implicit)
    return _apply(session, clock, session_id, turn_no, row, decision)


def request_language(
    session: Session, clock: Clock, session_id: str, turn_no: int, language: str
) -> LanguageTurn:
    """The agent model heard the retailer ask for `language` (tool switch_language). A request
    switches at once; a language that cannot be spoken is reported, never switched to."""
    if language not in LANGUAGE_CODES:
        raise AppError(
            "UNKNOWN_LANGUAGE", "That language is not known.", details={"language": language}
        )
    row = _row(session, session_id, lock=True)
    decision = request(_state(row), language, Source.MODEL)
    return _apply(session, clock, session_id, turn_no, row, decision)


def follow_reply(
    session: Session, clock: Clock, session_id: str, turn_no: int, language: str
) -> LanguageTurn:
    """The agent model marked its reply as `language` (LANGUAGE_FOLLOWS_MODEL): the call moves
    to it at once, so the same reply, the speech recogniser and the voice all use it."""
    row = _row(session, session_id, lock=True)
    return _apply(session, clock, session_id, turn_no, row, follow(_state(row), language))


def list_events(session: Session, session_id: str) -> list[LanguageEventView]:
    rows = session.scalars(
        select(LanguageEvent)
        .where(LanguageEvent.session_id == session_id)
        .order_by(LanguageEvent.turn_no, LanguageEvent.created_at)
    ).all()
    return [
        LanguageEventView(
            turn_no=r.turn_no,
            from_language=r.from_language,
            to_language=r.to_language,
            reason=r.reason,
            source=r.source,
        )
        for r in rows
    ]
