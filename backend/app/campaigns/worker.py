"""Call worker: claims jobs from the durable queue and places calls (plan M7, NFR-45/47).

Each job moves through committed steps, and the worker commits between them:

    QUEUED -> CLAIMED   (lease taken; nothing dialed; a crash here is safely requeued)
    CLAIMED -> DIALING  (attempt recorded BEFORE the call is placed)
    DIALING -> DONE     (session recorded; retry scheduled if the call did not connect)

If a worker dies while a job is DIALING, the job becomes UNKNOWN and is never re-dialed
automatically: the provider may already have rung the retailer. An operator reconciles it.
Do-not-call and the attempt limit are checked again at the moment of dialing, not only at
enqueue time.
"""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.campaigns.config import CampaignSettings
from app.campaigns.dialer import Dialer, DialerError, DialResult
from app.campaigns.eligibility import EligibilityFacts, Ineligible, ineligible_reasons
from app.campaigns.models import CallAttempt, CallJob, CallSession, Campaign
from app.campaigns.schemas import CallOutcome, JobStatus, JobType, TickReport
from app.campaigns.service import attempts_for, attempts_total, called_today, enqueue_job
from app.campaigns.timing import next_window_start, window_contains
from app.core.clock import Clock
from app.core.ids import IdPrefix, new_id
from app.retailers.service import get_retailer_context

ACTIVE_STATUSES = (JobStatus.CLAIMED.value, JobStatus.DIALING.value)


@dataclass
class _Counts:
    dialed: int = 0
    deferred: int = 0
    cancelled: int = 0
    requeued: int = 0
    unknown: int = 0
    details: dict[str, Any] = field(default_factory=dict)


def recover_expired_leases(session: Session, clock: Clock, counts: _Counts) -> None:
    """Undo the work of workers that stopped holding their jobs."""
    now = clock.now()
    for job in session.scalars(
        select(CallJob).where(CallJob.status == JobStatus.CLAIMED.value, CallJob.lease_until < now)
    ):
        job.status = JobStatus.QUEUED.value  # nothing was dialed: safe to run again
        job.not_before = now
        job.lease_owner = None
        job.lease_until = None
        job.updated_at = now
        counts.requeued += 1
    for job in session.scalars(
        select(CallJob).where(CallJob.status == JobStatus.DIALING.value, CallJob.lease_until < now)
    ):
        job.status = JobStatus.UNKNOWN.value  # may have been dialed: never re-dial
        job.note = "WORKER_LOST_WHILE_DIALING"
        job.updated_at = now
        attempt = session.get(CallAttempt, job.attempt_id)
        if attempt is not None:
            attempt.outcome = CallOutcome.OUTCOME_UNKNOWN.value
            attempt.finished_at = now
        counts.unknown += 1
    session.flush()


def _full_campaigns(session: Session) -> set[str]:
    """Campaigns already at their concurrent-call limit (plan NFR-21)."""
    active = dict(
        session.execute(
            select(CallJob.campaign_id, func.count())
            .where(CallJob.status.in_(ACTIVE_STATUSES), CallJob.campaign_id.is_not(None))
            .group_by(CallJob.campaign_id)
        ).all()
    )
    limits = dict(
        session.execute(select(Campaign.campaign_id, Campaign.max_concurrent_calls)).all()
    )
    return {c for c, n in active.items() if n >= limits.get(c, 0)}


def claim_next_job(
    session: Session, clock: Clock, settings: CampaignSettings, worker_id: str, counts: _Counts
) -> CallJob | None:
    """Claim the next job that may be called now. Jobs that may not be called are handled
    on the spot: cancelled (do-not-call, attempt limit, closed window) or pushed to the next
    opening (outside the calling window). Returns None when nothing is claimable."""
    now = clock.now()
    # Claims are serialised across workers, so the per-campaign limit counts exactly. The lock
    # is held only until this transaction commits, which is short.
    session.execute(text("SELECT pg_advisory_xact_lock(hashtext('claim-queue'))"))
    for _ in range(100):  # bounded: every pass changes at least one job
        full = _full_campaigns(session)
        query = (
            select(CallJob)
            .where(CallJob.status == JobStatus.QUEUED.value, CallJob.not_before <= now)
            .order_by(
                CallJob.not_before,
                CallJob.retailer_due.desc(),
                CallJob.priority.desc(),
                CallJob.job_id,
            )
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if full:
            query = query.where(CallJob.campaign_id.is_(None) | CallJob.campaign_id.not_in(full))
        job = session.scalars(query).first()
        if job is None:
            return None

        campaign = session.get(Campaign, job.campaign_id) if job.campaign_id else None
        if campaign is not None:
            if now > campaign.window_end:
                job.status, job.note = JobStatus.CANCELLED.value, "CAMPAIGN_WINDOW_CLOSED"
                job.updated_at = now
                counts.cancelled += 1
                continue
            if now < campaign.window_start:
                job.not_before = campaign.window_start
                job.updated_at = now
                counts.deferred += 1
                continue

        context = get_retailer_context(session, job.retailer_id, clock)
        # Only first-time outreach is limited to one call a day; retries and callbacks belong
        # to a conversation that is already in progress.
        is_first_outreach = job.job_type == JobType.INITIAL.value
        facts = EligibilityFacts(
            do_not_call=context.preferences.do_not_call,
            # A callback is the retailer's own request, so it is not limited by the cap.
            attempts_made=(
                0
                if job.job_type == JobType.CALLBACK.value
                else attempts_for(session, job.retailer_id)
            ),
            called_today=is_first_outreach and called_today(session, clock, job.retailer_id),
            in_window=window_contains(
                now,
                context.preferences.calling_window_start,
                context.preferences.calling_window_end,
            ),
            window_override=bool(campaign and campaign.window_override),
        )
        reasons = ineligible_reasons(facts, settings.max_attempts, check_window=True)
        if reasons:
            if reasons == [Ineligible.OUTSIDE_CALLING_WINDOW]:
                job.not_before = next_window_start(
                    now,
                    context.preferences.calling_window_start,
                    context.preferences.calling_window_end,
                )
                job.updated_at = now
                counts.deferred += 1
                continue
            job.status = JobStatus.CANCELLED.value
            job.note = ",".join(r.value for r in reasons)
            job.updated_at = now
            counts.cancelled += 1
            counts.details.setdefault("cancellations", []).append(
                {"job_id": job.job_id, "retailer_id": job.retailer_id, "reasons": job.note}
            )
            continue

        job.status = JobStatus.CLAIMED.value
        job.lease_owner = worker_id
        job.lease_until = now + settings.lease
        job.updated_at = now
        session.flush()
        return job
    return None


def start_attempt(
    session: Session, clock: Clock, settings: CampaignSettings, job: CallJob, counts: _Counts
) -> str | None:
    """Record the attempt before anything is dialed. Returns the attempt ID, or None if the
    attempt limit has been reached (the job is then cancelled, never dialed)."""
    now = clock.now()
    # Serialise attempt numbering per retailer, across workers (ADR-003: never a 4th attempt).
    session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"attempts:{job.retailer_id}"}
    )
    counts = job.job_type != JobType.CALLBACK.value
    if counts and attempts_for(session, job.retailer_id) >= settings.max_attempts:
        job.status = JobStatus.CANCELLED.value
        job.note = "MAX_ATTEMPTS_REACHED"
        job.updated_at = now
        counts.cancelled += 1
        return None
    attempt = CallAttempt(
        attempt_id=new_id(IdPrefix.CALL_ATTEMPT),
        retailer_id=job.retailer_id,
        attempt_no=attempts_total(session, job.retailer_id) + 1,
        job_id=job.job_id,
        campaign_id=job.campaign_id,
        counts_toward_cap=counts,
        started_at=now,
    )
    session.add(attempt)
    job.status = JobStatus.DIALING.value
    job.attempt_id = attempt.attempt_id
    job.lease_until = now + settings.lease
    job.updated_at = now
    session.flush()
    return attempt.attempt_id


def finish_dial(
    session: Session,
    clock: Clock,
    settings: CampaignSettings,
    job: CallJob,
    attempt_id: str,
    result: DialResult | None,
) -> str:
    """Record what happened to the call: a session, the outcome, and any retry."""
    now = clock.now()
    attempt = session.get(CallAttempt, attempt_id)
    if result is None:  # the call never connected
        outcome, session_status = CallOutcome.FAILED_TO_CONNECT, "ENDED"
        provider_call_id = None
    elif result.outcome == "ANSWERED":
        outcome, session_status = None, "ACTIVE"  # the conversation outcome comes later
        provider_call_id = result.provider_call_id
    else:
        outcome, session_status = CallOutcome.UNANSWERED, "ENDED"
        provider_call_id = result.provider_call_id

    call_session = CallSession(
        session_id=new_id(IdPrefix.CALL_SESSION),
        attempt_id=attempt_id,
        retailer_id=job.retailer_id,
        campaign_id=job.campaign_id,
        provider_call_id=provider_call_id,
        status=session_status,
        outcome=outcome.value if outcome else None,
        created_at=now,
        ended_at=now if session_status == "ENDED" else None,
    )
    session.add(call_session)
    attempt.outcome = outcome.value if outcome else "ANSWERED"
    attempt.finished_at = now if session_status == "ENDED" else None

    retry = outcome in (CallOutcome.UNANSWERED, CallOutcome.FAILED_TO_CONNECT)
    # Only outreach is retried; an unanswered callback is left for the operator to reschedule.
    if (
        retry
        and attempt.counts_toward_cap
        and attempts_for(session, job.retailer_id) < settings.max_attempts
    ):
        enqueue_job(
            session,
            clock,
            retailer_id=job.retailer_id,
            job_type=JobType.RETRY,
            not_before=now + settings.retry_backoff,
            campaign_id=job.campaign_id,
            priority=job.priority,
            retailer_due=job.retailer_due,
        )
    job.status = JobStatus.DONE.value
    job.lease_owner = None
    job.lease_until = None
    job.updated_at = now
    session.flush()
    return call_session.session_id


def run_tick(
    session_factory: sessionmaker[Session],
    clock: Clock,
    settings: CampaignSettings,
    dialer: Dialer,
    worker_id: str,
) -> TickReport:
    """One worker pass: recover leftovers, then claim and dial up to `claim_batch` jobs.

    Each step runs in its own committed transaction. An unexpected error from the dialer
    propagates and leaves the job DIALING, so it is never re-dialed automatically.
    """
    counts = _Counts()
    with session_factory() as session, session.begin():
        recover_expired_leases(session, clock, counts)

    for _ in range(settings.claim_batch):
        with session_factory() as session, session.begin():
            job = claim_next_job(session, clock, settings, worker_id, counts)
            if job is None:
                break
            job_id, retailer_id = job.job_id, job.retailer_id

        with session_factory() as session, session.begin():
            job = session.get(CallJob, job_id)
            attempt_id = start_attempt(session, clock, settings, job, counts)
            if attempt_id is None:
                continue

        try:
            result: DialResult | None = dialer.place_call(attempt_id, retailer_id)
        except DialerError:
            result = None  # connection failure: nothing reached the retailer

        with session_factory() as session, session.begin():
            job = session.get(CallJob, job_id)
            finish_dial(session, clock, settings, job, attempt_id, result)
            counts.dialed += 1

    return TickReport(
        dialed=counts.dialed,
        deferred=counts.deferred,
        cancelled=counts.cancelled,
        requeued=counts.requeued,
        unknown=counts.unknown,
        details=counts.details,
    )
