"""Campaigns service: campaigns, the job queue, call attempts and call sessions (M7).

Functions flush but never commit; the caller decides the transaction. The worker in
`worker.py` commits between its steps on purpose, so a crash leaves a well-defined state.
"""

from collections import Counter
from datetime import datetime, time
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.campaigns.config import CampaignSettings
from app.campaigns.eligibility import (
    EligibilityFacts,
    call_priority,
    ineligible_reasons,
)
from app.campaigns.models import CallAttempt, CallJob, CallSession, Campaign
from app.campaigns.schemas import (
    AGENT_OUTCOMES,
    CallOutcome,
    CallRecord,
    CampaignStatus,
    CampaignView,
    JobStatus,
    JobType,
    SessionView,
    SkippedRetailer,
    StartResult,
)
from app.core.clock import Clock
from app.core.errors import AppError
from app.core.ids import IdPrefix, new_id
from app.recommendations.schemas import RecommendationConfig
from app.retailers.service import get_distributor_id, get_retailer_context

MAX_SUMMARY_LENGTH = 1000
DEFAULT_RECOMMENDATION_CONFIG = RecommendationConfig()


# --- shared helpers ----------------------------------------------------------------------


def _load_campaign(session: Session, campaign_id: str, *, lock: bool = False) -> Campaign:
    campaign = session.get(Campaign, campaign_id, with_for_update=lock)
    if campaign is None:
        raise AppError(
            "CAMPAIGN_NOT_FOUND",
            "That campaign does not exist.",
            http_status=404,
            details={"campaign_id": campaign_id},
        )
    return campaign


def _day_start(clock: Clock) -> datetime:
    now = clock.now()
    return datetime.combine(now.date(), time(0), tzinfo=now.tzinfo)


def attempts_for(session: Session, retailer_id: str) -> int:
    """Outreach attempts counted against the cap (ADR-003). Callbacks are not counted."""
    return (
        session.scalar(
            select(func.count())
            .select_from(CallAttempt)
            .where(CallAttempt.retailer_id == retailer_id, CallAttempt.counts_toward_cap.is_(True))
        )
        or 0
    )


def attempts_total(session: Session, retailer_id: str) -> int:
    """Every attempt, for numbering. Unique per retailer."""
    return (
        session.scalar(
            select(func.count())
            .select_from(CallAttempt)
            .where(CallAttempt.retailer_id == retailer_id)
        )
        or 0
    )


def called_today(session: Session, clock: Clock, retailer_id: str) -> bool:
    return (
        session.scalar(
            select(func.count())
            .select_from(CallAttempt)
            .where(
                CallAttempt.retailer_id == retailer_id,
                CallAttempt.started_at >= _day_start(clock),
            )
        )
        > 0
    )


def enqueue_job(
    session: Session,
    clock: Clock,
    *,
    retailer_id: str,
    job_type: JobType,
    not_before: datetime,
    campaign_id: str | None = None,
    priority: Decimal = Decimal(0),
    retailer_due: bool = False,
) -> str:
    now = clock.now()
    job = CallJob(
        job_id=new_id(IdPrefix.CALL_JOB),
        campaign_id=campaign_id,
        retailer_id=retailer_id,
        job_type=job_type.value,
        status=JobStatus.QUEUED.value,
        not_before=not_before,
        priority=priority,
        retailer_due=retailer_due,
        created_at=now,
        updated_at=now,
    )
    session.add(job)
    session.flush()
    return job.job_id


def cancel_pending_jobs(session: Session, clock: Clock, retailer_id: str, note: str) -> int:
    """Cancel every job still waiting for this retailer (used on do-not-call)."""
    jobs = session.scalars(
        select(CallJob).where(
            CallJob.retailer_id == retailer_id, CallJob.status == JobStatus.QUEUED.value
        )
    ).all()
    for job in jobs:
        job.status = JobStatus.CANCELLED.value
        job.note = note
        job.updated_at = clock.now()
    session.flush()
    return len(jobs)


# --- campaigns ---------------------------------------------------------------------------


def create_campaign(
    session: Session,
    clock: Clock,
    *,
    name: str,
    retailer_ids: list[str],
    window_start: datetime,
    window_end: datetime,
    max_concurrent_calls: int = 5,
    window_override: bool = False,
) -> CampaignView:
    """Create a campaign in CREATED state. Nothing is called until it is started."""
    if not name.strip():
        raise AppError("INVALID_REQUEST", "A campaign needs a name.")
    if not retailer_ids or len(set(retailer_ids)) != len(retailer_ids):
        raise AppError("INVALID_REQUEST", "Give a non-empty list of distinct retailers.")
    for retailer_id in retailer_ids:
        get_distributor_id(session, retailer_id)  # RETAILER_NOT_FOUND
    if window_end <= window_start:
        raise AppError("INVALID_REQUEST", "The campaign window must end after it starts.")
    if max_concurrent_calls < 1:
        raise AppError("INVALID_REQUEST", "At least one concurrent call is required.")
    campaign = Campaign(
        campaign_id=new_id(IdPrefix.CAMPAIGN),
        name=name.strip(),
        status=CampaignStatus.CREATED.value,
        window_start=window_start,
        window_end=window_end,
        max_concurrent_calls=max_concurrent_calls,
        window_override=window_override,
        retailer_ids=list(retailer_ids),
        created_at=clock.now(),
    )
    session.add(campaign)
    session.flush()
    return get_campaign(session, campaign.campaign_id)


def get_campaign(session: Session, campaign_id: str) -> CampaignView:
    campaign = _load_campaign(session, campaign_id)
    counts = Counter(
        session.scalars(select(CallJob.status).where(CallJob.campaign_id == campaign_id))
    )
    return CampaignView(
        campaign_id=campaign.campaign_id,
        name=campaign.name,
        status=campaign.status,
        window_start=campaign.window_start,
        window_end=campaign.window_end,
        max_concurrent_calls=campaign.max_concurrent_calls,
        window_override=campaign.window_override,
        retailer_ids=list(campaign.retailer_ids),
        job_counts=dict(counts),
    )


def start_campaign(
    session: Session,
    clock: Clock,
    campaign_id: str,
    settings: CampaignSettings,
    *,
    recommendation_config: RecommendationConfig = DEFAULT_RECOMMENDATION_CONFIG,
) -> StartResult:
    """Re-check every retailer (DND, attempts, today) and queue the eligible ones.

    The calling window is not decided here: the worker checks it at the moment of each
    call, so a campaign that starts at night simply waits for the window to open.
    """
    campaign = _load_campaign(session, campaign_id, lock=True)
    if campaign.status != CampaignStatus.CREATED.value:
        raise AppError(
            "INVALID_TRANSITION",
            "Only a newly created campaign can be started.",
            http_status=409,
            details={"status": campaign.status},
        )
    now = clock.now()
    enqueued: list[str] = []
    skipped: list[SkippedRetailer] = []
    for retailer_id in campaign.retailer_ids:
        context = get_retailer_context(session, retailer_id, clock)
        facts = EligibilityFacts(
            do_not_call=context.preferences.do_not_call,
            attempts_made=attempts_for(session, retailer_id),
            called_today=called_today(session, clock, retailer_id),
            in_window=True,  # checked per call by the worker, not at start
            window_override=campaign.window_override,
        )
        reasons = ineligible_reasons(facts, settings.max_attempts, check_window=False)
        if reasons:
            skipped.append(
                SkippedRetailer(retailer_id=retailer_id, reasons=[r.value for r in reasons])
            )
            continue
        priority = call_priority(context, recommendation_config)
        enqueue_job(
            session,
            clock,
            retailer_id=retailer_id,
            job_type=JobType.INITIAL,
            not_before=max(now, campaign.window_start),
            campaign_id=campaign.campaign_id,
            priority=priority.overdue,
            retailer_due=priority.retailer_due,
        )
        enqueued.append(retailer_id)
    campaign.status = CampaignStatus.RUNNING.value
    campaign.started_at = now
    session.flush()
    return StartResult(campaign_id=campaign.campaign_id, enqueued=enqueued, skipped=skipped)


# --- call sessions -----------------------------------------------------------------------


def _session_view(row: CallSession) -> SessionView:
    return SessionView(
        session_id=row.session_id,
        attempt_id=row.attempt_id,
        campaign_id=row.campaign_id,
        retailer_id=row.retailer_id,
        status=row.status,
        provider_call_id=row.provider_call_id,
        outcome=row.outcome,
        order_id=row.order_id,
        summary=row.summary,
        created_at=row.created_at,
        ended_at=row.ended_at,
    )


def _load_session(session: Session, session_id: str) -> CallSession:
    row = session.get(CallSession, session_id)
    if row is None:
        raise AppError(
            "CALL_SESSION_NOT_FOUND",
            "That call session does not exist.",
            http_status=404,
            details={"session_id": session_id},
        )
    return row


def get_session(session: Session, session_id: str) -> SessionView:
    """The backend's view of a call. The agent takes retailer identity from here (ADR-003)."""
    return _session_view(_load_session(session, session_id))


def map_provider_call(session: Session, session_id: str, provider_call_id: str) -> SessionView:
    """Associate the telephony provider's call ID with this session (ADR-003). Idempotent."""
    row = _load_session(session, session_id)
    if row.provider_call_id == provider_call_id:
        return _session_view(row)
    if row.provider_call_id is not None:
        raise AppError(
            "PROVIDER_ID_CONFLICT", "This session already has a provider call ID.", http_status=409
        )
    taken = session.scalar(
        select(CallSession.session_id).where(CallSession.provider_call_id == provider_call_id)
    )
    if taken is not None:
        raise AppError(
            "PROVIDER_ID_CONFLICT", "That provider call ID is already in use.", http_status=409
        )
    row.provider_call_id = provider_call_id
    session.flush()
    return _session_view(row)


def complete_session(
    session: Session,
    clock: Clock,
    session_id: str,
    *,
    outcome: CallOutcome,
    summary: str | None = None,
    order_id: str | None = None,
) -> SessionView:
    """Close a conversation with its FR-16 outcome. Ended sessions cannot be changed."""
    row = _load_session(session, session_id)
    if row.status == "ENDED":
        raise AppError("CALL_ALREADY_ENDED", "This call has already ended.", http_status=409)
    if outcome not in AGENT_OUTCOMES:
        raise AppError(
            "INVALID_OUTCOME",
            "That outcome cannot be recorded for a conversation.",
            http_status=422,
            details={"outcome": outcome.value},
        )
    if outcome == CallOutcome.ORDER_SUBMITTED and not order_id:
        raise AppError("ORDER_ID_REQUIRED", "An order outcome needs the order ID.", http_status=422)
    if summary and len(summary) > MAX_SUMMARY_LENGTH:
        raise AppError("INVALID_REQUEST", "The summary is too long.", http_status=422)
    row.status = "ENDED"
    row.outcome = outcome.value
    row.summary = summary
    row.order_id = order_id
    row.ended_at = clock.now()
    attempt = session.get(CallAttempt, row.attempt_id)
    attempt.outcome = outcome.value
    attempt.finished_at = clock.now()
    session.flush()
    return _session_view(row)


def campaign_of_session(session: Session, session_id: str) -> str | None:
    return _load_session(session, session_id).campaign_id


def session_of_retailer_call(session: Session, session_id: str) -> tuple[str, str | None]:
    """(retailer_id, campaign_id) for a live session. Used by follow-ups."""
    row = _load_session(session, session_id)
    return row.retailer_id, row.campaign_id


def start_browser_call(session: Session, clock: Clock, retailer_id: str) -> SessionView:
    """An operator starts a browser (WebRTC) call to one retailer: the demo channel (plan
    7.0, 2026-12-09). The browser is the dialer, so the call is live at once."""
    return start_operator_call(session, clock, retailer_id, channel="BROWSER")


def start_operator_call(
    session: Session, clock: Clock, retailer_id: str, *, channel: str
) -> SessionView:
    """An operator's test call to one retailer, in the browser or by phone (M13).

    Do-not-call is never overridable (FR-01). An operator's test call does not count toward
    the outreach cap (ADR-003) and is not limited by the calling window or "already called
    today", which govern campaign dialing. A phone call's session is live from here; if the
    phone is never answered, `end_unanswered` closes it.
    """
    context = get_retailer_context(session, retailer_id, clock)  # RETAILER_NOT_FOUND
    if context.preferences.do_not_call:
        raise AppError("DO_NOT_CALL", "This retailer asked not to be called.", http_status=409)
    now = clock.now()
    job_id = enqueue_job(
        session, clock, retailer_id=retailer_id, job_type=JobType.INITIAL, not_before=now
    )
    job = session.get(CallJob, job_id)
    attempt = CallAttempt(
        attempt_id=new_id(IdPrefix.CALL_ATTEMPT),
        retailer_id=retailer_id,
        attempt_no=attempts_total(session, retailer_id) + 1,
        job_id=job_id,
        counts_toward_cap=False,
        outcome="ANSWERED",
        started_at=now,
    )
    session.add(attempt)
    session.flush()
    call = CallSession(
        session_id=new_id(IdPrefix.CALL_SESSION),
        attempt_id=attempt.attempt_id,
        retailer_id=retailer_id,
        status="ACTIVE",
        created_at=now,
    )
    session.add(call)
    job.status = JobStatus.DONE.value
    job.attempt_id = attempt.attempt_id
    job.note = f"{channel}_CALL"
    job.updated_at = now
    session.flush()
    return _session_view(call)


def set_provider_call_id(session: Session, session_id: str, provider_call_id: str) -> None:
    """The telephony provider's ID for the call (e.g. Exotel's CallSid), once it is placed."""
    _load_session(session, session_id).provider_call_id = provider_call_id
    session.flush()


def end_unanswered(session: Session, clock: Clock, session_id: str, outcome: CallOutcome) -> bool:
    """A placed call that never became a conversation: the phone was not answered, was busy,
    or the call failed (M13). Only UNANSWERED or FAILED_TO_CONNECT; a session that has already
    ended is left as it is. Returns whether it was closed now."""
    if outcome not in (CallOutcome.UNANSWERED, CallOutcome.FAILED_TO_CONNECT):
        raise AppError("INVALID_OUTCOME", "Not a dialing outcome.", http_status=422)
    row = _load_session(session, session_id)
    if row.status == "ENDED":
        return False
    now = clock.now()
    row.status, row.outcome, row.ended_at = "ENDED", outcome.value, now
    attempt = session.get(CallAttempt, row.attempt_id)
    attempt.outcome, attempt.finished_at = outcome.value, now
    session.flush()
    return True


# --- reporting (M14): read-only views of attempts and sessions ----------------------------


def _call_query():
    return (
        select(CallAttempt, CallJob.note, CallSession)
        .join(CallJob, CallJob.job_id == CallAttempt.job_id)
        .outerjoin(CallSession, CallSession.attempt_id == CallAttempt.attempt_id)
    )


def _record(attempt: CallAttempt, note: str | None, call: CallSession | None) -> CallRecord:
    return CallRecord(
        attempt_id=attempt.attempt_id,
        job_id=attempt.job_id,
        job_note=note,
        campaign_id=attempt.campaign_id,
        retailer_id=attempt.retailer_id,
        attempt_no=attempt.attempt_no,
        counts_toward_cap=attempt.counts_toward_cap,
        attempt_outcome=attempt.outcome,
        attempt_started_at=attempt.started_at,
        session_id=call.session_id if call else None,
        session_status=call.status if call else None,
        outcome=call.outcome if call else None,
        order_id=call.order_id if call else None,
        provider_call_id=call.provider_call_id if call else None,
        session_started_at=call.created_at if call else None,
        session_ended_at=call.ended_at if call else None,
    )


def call_records(session: Session, *, campaign_id: str | None = None) -> list[CallRecord]:
    """Every call attempt with its session, oldest first; one campaign's if given. One query."""
    query = _call_query().order_by(CallAttempt.started_at, CallAttempt.attempt_id)
    if campaign_id is not None:
        query = query.where(CallAttempt.campaign_id == campaign_id)
    return [_record(a, note, c) for a, note, c in session.execute(query).all()]


def find_call(session: Session, any_id: str) -> CallRecord | None:
    """The call a session, attempt, job or provider call ID belongs to (trace, M14)."""
    query = _call_query().where(
        or_(
            CallSession.session_id == any_id,
            CallAttempt.attempt_id == any_id,
            CallAttempt.job_id == any_id,
            CallSession.provider_call_id == any_id,
        )
    )
    row = session.execute(query.limit(1)).first()
    return _record(*row) if row else None
