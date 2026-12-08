"""The call worker on committed data: restarts, no double dials, limits, races (NFR-45/47).

These run on real Postgres with real commits between worker steps, because that is what a
crash would interrupt.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.campaigns import service as campaigns
from app.campaigns.dialer import FakeDialer
from app.campaigns.models import CallAttempt, CallJob, CallSession
from app.campaigns.schemas import JobStatus
from app.campaigns.worker import _Counts, claim_next_job, run_tick
from app.retailers import service as retailers
from tests.campaigns.conftest import IST, at

pytestmark = pytest.mark.db

START = at(9).now()
END = START.replace(hour=23)


class WorkerCrash(BaseException):
    """Stands in for a killed process (not an Exception, so nothing catches it)."""


def _start(committed, settings, retailer_ids, *, clock=None, override=True, max_concurrent=5):
    clock = clock or at(11)
    with committed() as session, session.begin():
        view = campaigns.create_campaign(
            session,
            clock,
            name="pilot",
            retailer_ids=retailer_ids,
            window_start=START,
            window_end=END,
            window_override=override,
            max_concurrent_calls=max_concurrent,
        )
        result = campaigns.start_campaign(session, clock, view.campaign_id, settings)
    return view.campaign_id, result


def _tick(committed, settings, dialer, clock, worker="w1"):
    return run_tick(committed, clock, settings, dialer, worker)


def _count(committed, model, **where):
    with committed() as session:
        query = select(func.count()).select_from(model)
        for key, value in where.items():
            query = query.where(getattr(model, key) == value)
        return session.scalar(query)


def _job_status(committed, retailer_id):
    with committed() as session:
        return session.scalars(
            select(CallJob.status).where(CallJob.retailer_id == retailer_id)
        ).all()


def test_each_eligible_retailer_is_dialed_exactly_once(committed, settings):
    _start(committed, settings, ["R002", "R003"])
    dialer = FakeDialer()
    report = _tick(committed, settings, dialer, at(11))
    assert report.dialed == 2
    assert sorted(r for _, r in dialer.calls) == ["R002", "R003"]
    assert _count(committed, CallAttempt) == 2
    assert _count(committed, CallSession, status="ACTIVE") == 2  # answered: agent takes over


def test_do_not_call_set_after_queueing_is_cancelled_at_dial_time(committed, settings):
    _start(committed, settings, ["R002"])
    with committed() as session, session.begin():
        retailers.set_do_not_call(session, "R002")
    dialer = FakeDialer()
    report = _tick(committed, settings, dialer, at(11))
    assert report.dialed == 0 and dialer.dials_for("R002") == 0
    assert _job_status(committed, "R002") == [JobStatus.CANCELLED.value]


def test_a_fourth_attempt_is_never_created(committed, settings):
    """ADR-003: three attempts already exist, so the queued job is cancelled, never dialed."""
    _start(committed, settings, ["R003"])
    with committed() as session, session.begin():
        job = session.scalar(select(CallJob).where(CallJob.retailer_id == "R003"))
        for n in range(1, 4):
            session.add(
                CallAttempt(
                    attempt_id=f"CALLATT_OLD{n}",
                    retailer_id="R003",
                    attempt_no=n,
                    job_id=job.job_id,
                    started_at=at(11).now() - timedelta(days=n),
                )
            )
    dialer = FakeDialer()
    _tick(committed, settings, dialer, at(11))
    assert dialer.dials_for("R003") == 0
    assert _count(committed, CallAttempt, retailer_id="R003") == 3


def test_unanswered_calls_retry_with_backoff_and_stop_at_three(committed, settings):
    _start(committed, settings, ["R003"])
    dialer = FakeDialer({"R003": ["UNANSWERED", "UNANSWERED", "UNANSWERED", "UNANSWERED"]})
    _tick(committed, settings, dialer, at(11))  # attempt 1 at 11:00
    assert dialer.dials_for("R003") == 1
    _tick(committed, settings, dialer, at(12, 30))  # too early: backoff is 2 hours
    assert dialer.dials_for("R003") == 1
    _tick(committed, settings, dialer, at(13, 5))  # attempt 2
    _tick(committed, settings, dialer, at(15, 30))  # attempt 3
    _tick(committed, settings, dialer, at(22))  # the limit: nothing more
    assert dialer.dials_for("R003") == 3
    assert _count(committed, CallAttempt, retailer_id="R003") == 3


def test_connection_failure_is_recorded_and_retried(committed, settings):
    _start(committed, settings, ["R002"])
    dialer = FakeDialer({"R002": ["CONNECT_FAILED"]})
    _tick(committed, settings, dialer, at(11))
    with committed() as session:
        attempt = session.scalar(select(CallAttempt).where(CallAttempt.retailer_id == "R002"))
        assert attempt.outcome == "FAILED_TO_CONNECT"
        session_row = session.scalar(select(CallSession).where(CallSession.retailer_id == "R002"))
        assert session_row.status == "ENDED" and session_row.provider_call_id is None
    assert _job_status(committed, "R002").count(JobStatus.QUEUED.value) == 1  # the retry


def test_worker_lost_after_claim_is_requeued_and_dialed_exactly_once(committed, settings):
    """Crash before dialing: nothing reached the retailer, so the job runs again, once."""
    _start(committed, settings, ["R002"])
    with committed() as session, session.begin():
        claimed = claim_next_job(session, at(11), settings, "dead-worker", _Counts())
        assert claimed is not None
    dialer = FakeDialer()
    recovered = _tick(committed, settings, dialer, at(11, 10))  # past the 5-minute lease
    assert recovered.requeued == 1
    assert dialer.dials_for("R002") == 1


def test_worker_lost_while_dialing_becomes_unknown_and_is_never_redialed(committed, settings):
    """Crash during the call: the provider may have rung the retailer, so no automatic re-dial."""
    _start(committed, settings, ["R002"])

    class CrashingDialer(FakeDialer):
        def place_call(self, attempt_id, retailer_id):
            self.calls.append((attempt_id, retailer_id))
            raise WorkerCrash()

    crashing = CrashingDialer()
    with pytest.raises(WorkerCrash):
        _tick(committed, settings, crashing, at(11))
    assert _job_status(committed, "R002") == [JobStatus.DIALING.value]

    survivor = FakeDialer()
    _tick(committed, settings, survivor, at(11, 10))
    assert survivor.dials_for("R002") == 0
    assert _job_status(committed, "R002") == [JobStatus.UNKNOWN.value]
    with committed() as session:
        attempt = session.scalar(select(CallAttempt).where(CallAttempt.retailer_id == "R002"))
        assert attempt.outcome == "OUTCOME_UNKNOWN"


def test_outside_the_calling_window_the_call_waits_for_the_window(committed, settings):
    """R002's window is 17:00-19:00: at 11:00 the call is deferred to 17:00, not dialed."""
    _start(committed, settings, ["R002"], override=False)
    dialer = FakeDialer()
    report = _tick(committed, settings, dialer, at(11))
    assert report.dialed == 0 and report.deferred >= 1
    with committed() as session:
        job = session.scalar(select(CallJob).where(CallJob.retailer_id == "R002"))
        # Stored in UTC; the calling window is IST, so convert before checking the hour.
        assert job.not_before.astimezone(IST).hour == 17 and job.status == "QUEUED"
    _tick(committed, settings, dialer, at(17, 5))
    assert dialer.dials_for("R002") == 1


def test_window_override_lets_the_operator_call_now_but_not_dnc(committed, settings):
    _start(committed, settings, ["R002", "R001"], override=True)
    dialer = FakeDialer()
    _tick(committed, settings, dialer, at(11))
    assert dialer.dials_for("R002") == 1
    assert dialer.dials_for("R001") == 0


def test_campaign_window_closing_cancels_pending_calls(committed, settings):
    _start(committed, settings, ["R002"])
    dialer = FakeDialer()
    _tick(committed, settings, dialer, at(11, day=START + timedelta(days=1)))
    assert dialer.dials_for("R002") == 0
    with committed() as session:
        assert session.scalar(select(CallJob.note)) == "CAMPAIGN_WINDOW_CLOSED"


def test_a_retailer_is_not_called_twice_in_one_day_by_a_new_campaign(committed, settings):
    _start(committed, settings, ["R002"])
    dialer = FakeDialer()
    _tick(committed, settings, dialer, at(11))
    _start(committed, settings, ["R002"])
    _tick(committed, settings, dialer, at(12))
    assert dialer.dials_for("R002") == 1


def test_campaign_concurrency_limit_holds_while_jobs_are_in_flight(committed, settings):
    _start(committed, settings, ["R002", "R003", "R004"], max_concurrent=2)
    with committed() as session, session.begin():
        assert claim_next_job(session, at(11), settings, "a", _Counts()) is not None
    with committed() as session, session.begin():
        assert claim_next_job(session, at(11), settings, "b", _Counts()) is not None
    with committed() as session, session.begin():
        assert claim_next_job(session, at(11), settings, "c", _Counts()) is None


def test_racing_workers_never_double_dial(committed, settings):
    """Three workers ticking at once over eight retailers: each is dialed exactly once."""
    retailers_to_call = ["R002", "R003", "R004", "R005", "R006", "R007", "R008", "R009"]
    _start(committed, settings, retailers_to_call, max_concurrent=8)
    dialer = FakeDialer()
    clock = at(11)
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [
            pool.submit(_tick, committed, settings, dialer, clock, f"w{i}") for i in range(3)
        ]
        reports = [f.result() for f in futures]
    assert sum(r.dialed for r in reports) == len(retailers_to_call)
    for retailer in retailers_to_call:
        assert dialer.dials_for(retailer) == 1, retailer
    assert _count(committed, CallAttempt) == len(retailers_to_call)


def test_a_callback_does_not_use_up_the_attempt_cap(committed, settings):
    """Owner decision: only outreach counts toward the three-attempt cap. A callback the
    retailer asked for still happens after three outreach attempts. R002's window is 17-19."""
    from app.campaigns.models import CallJob
    from app.campaigns.schemas import JobType

    with committed() as session, session.begin():
        dummy = campaigns.enqueue_job(
            session, at(9), retailer_id="R002", job_type=JobType.INITIAL, not_before=at(9).now()
        )
        session.get(CallJob, dummy).status = "DONE"
        for n in range(1, 4):
            session.add(
                CallAttempt(
                    attempt_id=f"CALLATT_CAP{n}",
                    retailer_id="R002",
                    attempt_no=n,
                    job_id=dummy,
                    counts_toward_cap=True,
                    started_at=at(9).now() - timedelta(days=n),
                )
            )
        campaigns.enqueue_job(
            session, at(18), retailer_id="R002", job_type=JobType.CALLBACK, not_before=at(18).now()
        )
    dialer = FakeDialer()
    report = _tick(committed, settings, dialer, at(18, 5))
    assert report.dialed == 1 and dialer.dials_for("R002") == 1
    with committed() as session:
        uncounted = session.scalars(
            select(CallAttempt).where(CallAttempt.counts_toward_cap.is_(False))
        ).all()
        assert len(uncounted) == 1
        assert campaigns.attempts_for(session, "R002") == 3
