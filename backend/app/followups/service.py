"""Follow-ups: callbacks, escalations, market insights and do-not-call (plan M7, FR-14/15).

Every follow-up is tied to a live call session, and the retailer comes from that session
(ADR-003). Nothing here tells the retailer something happened unless the record exists: the
agent reports only what these functions return (ADR-001, ADR-018).
"""

from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.campaigns.schemas import JobType
from app.campaigns.service import cancel_pending_jobs, enqueue_job, get_session
from app.campaigns.timing import resolve_callback
from app.core.clock import Clock
from app.core.errors import AppError
from app.core.ids import IdPrefix, new_id
from app.followups.models import Callback, Escalation, MarketInsight
from app.followups.schemas import (
    CallbackView,
    DoNotCallResult,
    EscalationView,
    InsightView,
)
from app.retailers.service import get_retailer_context, set_do_not_call

CALLBACK_REASONS = frozenset({"RETAILER_REQUEST", "BUSY_NOW", "NEEDS_TO_CHECK_STOCK"})
ESCALATION_REASONS = frozenset(
    {
        "PREVIOUS_ORDER_COMPLAINT",
        "HUMAN_REQUESTED",
        "UNSUPPORTED_REQUEST",
        "RETAILER_DISTRESSED",
        "ABUSIVE_LANGUAGE",
        "REPEATED_CLARIFICATION_FAILURE",
        "TOOL_FAILURE",
        # Raised by the backend only, never by the model's escalate_to_human (M12):
        "ORDER_SUBMISSION_PENDING",  # the order system never answered a confirmed order
        "PROVIDER_FAILURE",  # the model kept failing; the call was closed politely
    }
)
MAX_NOTE_LENGTH = 500


class MarketInsightCategory(StrEnum):
    COMPETITOR_PROMOTION = "COMPETITOR_PROMOTION"
    STOCK_SITUATION = "STOCK_SITUATION"
    PRICE_FEEDBACK = "PRICE_FEEDBACK"
    OTHER = "OTHER"


def _live_session(session: Session, session_id: str):
    view = get_session(session, session_id)  # CALL_SESSION_NOT_FOUND
    if view.status != "ACTIVE":
        raise AppError("CALL_ALREADY_ENDED", "This call has already ended.", http_status=409)
    return view


def schedule_callback(
    session: Session,
    clock: Clock,
    *,
    session_id: str,
    reason: str,
    after=None,
    at=None,
) -> CallbackView:
    """Book a callback inside the retailer's calling window (FR-14, CS02, D-11)."""
    if reason not in CALLBACK_REASONS:
        raise AppError(
            "INVALID_REASON",
            "Unknown callback reason.",
            http_status=422,
            details={"reason": reason},
        )
    live = _live_session(session, session_id)
    context = get_retailer_context(session, live.retailer_id, clock)
    if context.preferences.do_not_call:
        raise AppError(
            "RETAILER_DO_NOT_CALL", "This retailer asked not to be called.", http_status=409
        )
    prefs = context.preferences
    resolved, note = resolve_callback(
        clock.now(), prefs.calling_window_start, prefs.calling_window_end, after=after, at=at
    )
    job_id = enqueue_job(
        session,
        clock,
        retailer_id=live.retailer_id,
        job_type=JobType.CALLBACK,
        not_before=resolved,
        campaign_id=live.campaign_id,
    )
    row = Callback(
        callback_id=new_id(IdPrefix.CALLBACK),
        retailer_id=live.retailer_id,
        session_id=session_id,
        job_id=job_id,
        requested_at=resolved,
        reason=reason,
        status="SCHEDULED",
        note=note,
        created_at=clock.now(),
    )
    session.add(row)
    session.flush()
    return CallbackView(
        callback_id=row.callback_id,
        retailer_id=row.retailer_id,
        job_id=job_id,
        requested_at=resolved,
        status="SCHEDULED",
        note=note,
    )


def create_escalation(
    session: Session,
    clock: Clock,
    *,
    session_id: str,
    reason_code: str,
    summary: str,
) -> EscalationView:
    """Hand the conversation to a person (FR-15). The summary is neutral wording (NFR-50)."""
    if reason_code not in ESCALATION_REASONS:
        raise AppError(
            "INVALID_REASON",
            "Unknown escalation reason.",
            http_status=422,
            details={"reason_code": reason_code},
        )
    if not summary or not summary.strip() or len(summary) > MAX_NOTE_LENGTH * 2:
        raise AppError("INVALID_REQUEST", "Give a short summary of the situation.", http_status=422)
    live = _live_session(session, session_id)
    row = Escalation(
        escalation_id=new_id(IdPrefix.ESCALATION),
        retailer_id=live.retailer_id,
        session_id=session_id,
        reason_code=reason_code,
        summary=summary.strip(),
        status="CREATED",
        created_at=clock.now(),
    )
    session.add(row)
    session.flush()
    return EscalationView(
        escalation_id=row.escalation_id,
        retailer_id=row.retailer_id,
        reason_code=reason_code,
        status="CREATED",
    )


def record_market_insight(
    session: Session,
    clock: Clock,
    *,
    session_id: str,
    category: MarketInsightCategory,
    note: str,
) -> InsightView:
    """Keep a market signal from the conversation (CS19). Never creates an order."""
    if not note or not note.strip() or len(note) > MAX_NOTE_LENGTH:
        raise AppError(
            "INVALID_REQUEST", "Give a short note (up to 500 characters).", http_status=422
        )
    try:
        category = MarketInsightCategory(category)
    except ValueError:
        raise AppError(
            "INVALID_REASON",
            "Unknown market insight category.",
            http_status=422,
            details={"category": str(category)},
        ) from None
    live = _live_session(session, session_id)
    row = MarketInsight(
        insight_id=new_id(IdPrefix.INSIGHT),
        retailer_id=live.retailer_id,
        session_id=session_id,
        category=category.value,
        note=note.strip(),
        created_at=clock.now(),
    )
    session.add(row)
    session.flush()
    return InsightView(
        insight_id=row.insight_id, retailer_id=row.retailer_id, category=row.category
    )


def mark_do_not_call(session: Session, clock: Clock, *, session_id: str) -> DoNotCallResult:
    """Record "do not call again" (CS16). Pending calls and callbacks for the retailer stop.

    The flag is permanent here: nothing in the prototype clears it.
    """
    live = _live_session(session, session_id)
    set_do_not_call(session, live.retailer_id)
    cancelled_jobs = cancel_pending_jobs(session, clock, live.retailer_id, note="DO_NOT_CALL")
    callbacks = session.scalars(
        select(Callback).where(
            Callback.retailer_id == live.retailer_id, Callback.status == "SCHEDULED"
        )
    ).all()
    for callback in callbacks:
        callback.status = "CANCELLED"
        callback.note = "DO_NOT_CALL"
    session.flush()
    return DoNotCallResult(
        retailer_id=live.retailer_id,
        do_not_call=True,
        cancelled_jobs=cancelled_jobs,
        cancelled_callbacks=len(callbacks),
    )


def has_escalation(session: Session, session_id: str, reason_code: str) -> bool:
    """True if an escalation with this reason already exists for the call (no duplicates)."""
    return (
        session.scalar(
            select(Escalation.escalation_id).where(
                Escalation.session_id == session_id, Escalation.reason_code == reason_code
            )
        )
        is not None
    )


# --- reporting (M14) ----------------------------------------------------------------------


def escalations_by_call(session: Session, session_ids: set[str]) -> dict[str, list[str]]:
    """Escalation reason codes per call, in one query."""
    if not session_ids:
        return {}
    rows = session.execute(
        select(Escalation.session_id, Escalation.reason_code)
        .where(Escalation.session_id.in_(session_ids))
        .order_by(Escalation.created_at)
    ).all()
    result: dict[str, list[str]] = {}
    for call_id, reason in rows:
        result.setdefault(call_id, []).append(reason)
    return result


def callbacks_by_call(session: Session, session_ids: set[str]) -> dict[str, list[str]]:
    """Scheduled callback reasons per call, in one query."""
    if not session_ids:
        return {}
    rows = session.execute(
        select(Callback.session_id, Callback.reason).where(
            Callback.session_id.in_(session_ids), Callback.status == "SCHEDULED"
        )
    ).all()
    result: dict[str, list[str]] = {}
    for call_id, reason in rows:
        result.setdefault(call_id, []).append(reason)
    return result
