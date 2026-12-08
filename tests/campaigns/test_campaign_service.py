"""Campaign creation, start-time eligibility and call sessions (plan M7 acceptance)."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.campaigns import service as campaigns
from app.campaigns.models import CallAttempt, CallJob
from app.campaigns.schemas import CallOutcome
from app.core.errors import AppError
from tests.campaigns.conftest import DAY, at
from tests.campaigns.helpers import job_for as _job
from tests.campaigns.helpers import live_session as _live_session

pytestmark = pytest.mark.db

START = DAY.replace(hour=9)
END = DAY.replace(hour=23)


def _campaign(session, clock, retailer_ids, **kwargs):
    return campaigns.create_campaign(
        session,
        clock,
        name="GT pilot",
        retailer_ids=retailer_ids,
        window_start=START,
        window_end=END,
        **kwargs,
    )


def test_dnc_retailers_are_never_queued_even_with_the_window_override(db_session, settings):
    """Plan M7 acceptance: R001, R025 and R082 are DND in the workbook."""
    clock = at(11)
    campaign = _campaign(db_session, clock, ["R001", "R025", "R082", "R002"], window_override=True)
    result = campaigns.start_campaign(db_session, clock, campaign.campaign_id, settings)
    assert result.enqueued == ["R002"]
    assert {s.retailer_id for s in result.skipped} == {"R001", "R025", "R082"}
    assert all(s.reasons == ["DO_NOT_CALL"] for s in result.skipped)
    queued = db_session.scalars(select(CallJob.retailer_id)).all()
    assert "R001" not in queued and "R025" not in queued and "R082" not in queued


def test_start_twice_is_refused(db_session, settings):
    clock = at(11)
    campaign = _campaign(db_session, clock, ["R002"])
    campaigns.start_campaign(db_session, clock, campaign.campaign_id, settings)
    with pytest.raises(AppError) as exc:
        campaigns.start_campaign(db_session, clock, campaign.campaign_id, settings)
    assert exc.value.code == "INVALID_TRANSITION"


def test_retailer_already_called_today_is_skipped_at_start(db_session, settings):
    clock = at(11)
    campaign = _campaign(db_session, clock, ["R002"])
    campaigns.start_campaign(db_session, clock, campaign.campaign_id, settings)
    # Make an attempt for R002 that started earlier today.
    job = db_session.scalar(select(CallJob).where(CallJob.retailer_id == "R002"))
    db_session.add(
        CallAttempt(
            attempt_id="CALLATT_TODAY",
            retailer_id="R002",
            attempt_no=1,
            job_id=job.job_id,
            started_at=clock.now(),
        )
    )
    db_session.flush()
    second = _campaign(db_session, clock, ["R002"])
    result = campaigns.start_campaign(db_session, clock, second.campaign_id, settings)
    assert result.enqueued == []
    assert result.skipped[0].reasons == ["ALREADY_CALLED_TODAY"]


def test_retailer_at_the_attempt_limit_is_skipped(db_session, settings):
    clock = at(11)
    campaign = _campaign(db_session, clock, ["R003"])
    job = _job(db_session, clock, "R003")
    for n in range(1, 4):
        db_session.add(
            CallAttempt(
                attempt_id=f"CALLATT_{n}",
                retailer_id="R003",
                attempt_no=n,
                job_id=job.job_id,
                started_at=clock.now() - timedelta(days=n),
            )
        )
    db_session.flush()
    result = campaigns.start_campaign(db_session, clock, campaign.campaign_id, settings)
    assert result.skipped[0].reasons == ["MAX_ATTEMPTS_REACHED"]


def test_campaign_validation(db_session):
    clock = at(11)
    with pytest.raises(AppError) as unknown:
        _campaign(db_session, clock, ["R999"])
    assert unknown.value.code == "RETAILER_NOT_FOUND"
    with pytest.raises(AppError) as duplicate:
        _campaign(db_session, clock, ["R002", "R002"])
    assert duplicate.value.code == "INVALID_REQUEST"
    with pytest.raises(AppError) as backwards:
        campaigns.create_campaign(
            db_session, clock, name="x", retailer_ids=["R002"], window_start=END, window_end=START
        )
    assert backwards.value.code == "INVALID_REQUEST"
    with pytest.raises(AppError):
        _campaign(db_session, clock, ["R002"], max_concurrent_calls=0)


def test_new_campaign_is_created_not_started(db_session):
    view = _campaign(db_session, at(11), ["R002"])
    assert view.status == "CREATED"
    assert view.job_counts == {}


def test_session_takes_identity_from_the_backend_and_ends_once(db_session, settings):
    session_id = _live_session(db_session, "R002")
    view = campaigns.get_session(db_session, session_id)
    assert view.retailer_id == "R002" and view.status == "ACTIVE"
    ended = campaigns.complete_session(
        db_session,
        at(11),
        session_id,
        outcome=CallOutcome.CALLBACK_REQUESTED,
        summary="Asked to call after 5 PM",
    )
    assert (ended.status, ended.outcome) == ("ENDED", "CALLBACK_REQUESTED")
    with pytest.raises(AppError) as exc:
        campaigns.complete_session(db_session, at(11), session_id, outcome=CallOutcome.NO_ORDER)
    assert exc.value.code == "CALL_ALREADY_ENDED"


@pytest.mark.parametrize(
    "outcome", [CallOutcome.UNANSWERED, CallOutcome.FAILED_TO_CONNECT, CallOutcome.OUTCOME_UNKNOWN]
)
def test_agent_cannot_record_telephony_only_outcomes(db_session, outcome):
    session_id = _live_session(db_session, "R002")
    with pytest.raises(AppError) as exc:
        campaigns.complete_session(db_session, at(11), session_id, outcome=outcome)
    assert exc.value.code == "INVALID_OUTCOME"


def test_order_outcome_needs_the_order_id(db_session):
    session_id = _live_session(db_session, "R002")
    with pytest.raises(AppError) as exc:
        campaigns.complete_session(
            db_session, at(11), session_id, outcome=CallOutcome.ORDER_SUBMITTED
        )
    assert exc.value.code == "ORDER_ID_REQUIRED"


def test_provider_call_id_maps_once_and_conflicts_are_refused(db_session):
    first = _live_session(db_session, "R002")
    second = _live_session(db_session, "R003")
    campaigns.map_provider_call(db_session, first, "PROV-1")
    assert campaigns.map_provider_call(db_session, first, "PROV-1").provider_call_id == "PROV-1"
    with pytest.raises(AppError) as taken:
        campaigns.map_provider_call(db_session, second, "PROV-1")
    assert taken.value.code == "PROVIDER_ID_CONFLICT"
    with pytest.raises(AppError) as changed:
        campaigns.map_provider_call(db_session, first, "PROV-2")
    assert changed.value.code == "PROVIDER_ID_CONFLICT"


def test_unknown_session(db_session):
    with pytest.raises(AppError) as exc:
        campaigns.get_session(db_session, "SESSION_NOPE")
    assert exc.value.code == "CALL_SESSION_NOT_FOUND"
