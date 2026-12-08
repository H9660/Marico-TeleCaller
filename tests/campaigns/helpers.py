"""Shared test helpers for campaign and follow-up tests."""

from app.campaigns import service as campaigns
from app.campaigns.models import CallAttempt, CallJob, CallSession
from app.campaigns.schemas import JobType
from app.core.ids import IdPrefix, new_id
from tests.campaigns.conftest import at


def job_for(session, clock, retailer_id):
    job_id = campaigns.enqueue_job(
        session, clock, retailer_id=retailer_id, job_type=JobType.INITIAL, not_before=clock.now()
    )
    return session.get(CallJob, job_id)


def live_session(session, retailer_id, clock=None):
    """A live conversation with one attempt, created directly (the worker is tested separately)."""
    clock = clock or at(11)
    job = job_for(session, clock, retailer_id)
    attempt_no = campaigns.attempts_for(session, retailer_id) + 1
    attempt = CallAttempt(
        attempt_id=new_id(IdPrefix.CALL_ATTEMPT),
        retailer_id=retailer_id,
        attempt_no=attempt_no,
        job_id=job.job_id,
        started_at=clock.now(),
    )
    session.add(attempt)
    session.flush()
    live = CallSession(
        session_id=new_id(IdPrefix.CALL_SESSION),
        attempt_id=attempt.attempt_id,
        retailer_id=retailer_id,
        status="ACTIVE",
        created_at=clock.now(),
    )
    session.add(live)
    session.flush()
    return live.session_id
