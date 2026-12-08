"""Callbacks, escalations, market insights, do-not-call (plan M7; FR-14/15; CS02/10/16/19)."""

from datetime import time
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.campaigns import service as campaigns
from app.campaigns.models import CallJob
from app.campaigns.schemas import CallOutcome
from app.core.errors import AppError
from app.followups import service as followups
from app.followups.models import Callback, Escalation, MarketInsight
from app.followups.service import MarketInsightCategory
from app.retailers.models import RetailerPreference
from tests.campaigns.conftest import at
from tests.campaigns.helpers import live_session

pytestmark = pytest.mark.db


IST = ZoneInfo("Asia/Kolkata")


def test_callback_after_five_pm_becomes_a_scheduled_job_at_a_concrete_time(db_session):
    """Plan M7 acceptance. R002's window is 17:00-19:00."""
    session_id = live_session(db_session, "R002", at(11))
    view = followups.schedule_callback(
        db_session, at(11), session_id=session_id, reason="RETAILER_REQUEST", after=time(17)
    )
    assert view.requested_at == at(17).now()
    assert view.requested_at.tzinfo is not None
    job = db_session.get(CallJob, view.job_id)
    assert (job.status, job.job_type, job.not_before) == ("QUEUED", "CALLBACK", view.requested_at)
    stored = db_session.scalar(select(Callback).where(Callback.callback_id == view.callback_id))
    assert stored.status == "SCHEDULED" and stored.job_id == view.job_id


def test_exact_callback_time_outside_the_window_is_refused(db_session):
    session_id = live_session(db_session, "R002", at(11))
    with pytest.raises(AppError) as exc:
        followups.schedule_callback(
            db_session, at(11), session_id=session_id, reason="BUSY_NOW", at=at(11, 30).now()
        )
    assert exc.value.code == "CALLBACK_OUTSIDE_WINDOW"


def test_callback_for_a_do_not_call_retailer_is_refused(db_session):
    session_id = live_session(db_session, "R001", at(11))  # DND in the workbook
    with pytest.raises(AppError) as exc:
        followups.schedule_callback(
            db_session, at(11), session_id=session_id, reason="RETAILER_REQUEST", after=time(17)
        )
    assert exc.value.code == "RETAILER_DO_NOT_CALL"


def test_callback_reason_is_validated(db_session):
    session_id = live_session(db_session, "R002", at(11))
    with pytest.raises(AppError) as exc:
        followups.schedule_callback(
            db_session, at(11), session_id=session_id, reason="BORED", after=time(17)
        )
    assert exc.value.code == "INVALID_REASON"


def test_follow_up_needs_a_live_session(db_session):
    session_id = live_session(db_session, "R002", at(11))
    campaigns.complete_session(db_session, at(11), session_id, outcome=CallOutcome.NO_ORDER)
    with pytest.raises(AppError) as exc:
        followups.schedule_callback(
            db_session, at(11), session_id=session_id, reason="BUSY_NOW", after=time(17)
        )
    assert exc.value.code == "CALL_ALREADY_ENDED"


def test_escalation_records_neutral_summary_with_retailer_and_session(db_session):
    session_id = live_session(db_session, "R002", at(11))
    view = followups.create_escalation(
        db_session,
        at(11),
        session_id=session_id,
        reason_code="PREVIOUS_ORDER_COMPLAINT",
        summary="Retailer says last order had the wrong quantity.",
    )
    row = db_session.scalar(
        select(Escalation).where(Escalation.escalation_id == view.escalation_id)
    )
    assert (row.retailer_id, row.session_id, row.status) == ("R002", session_id, "CREATED")


@pytest.mark.parametrize(
    ("reason", "summary"),
    [
        ("MOOD", "Something happened."),
        ("HUMAN_REQUESTED", "   "),
        ("HUMAN_REQUESTED", "x" * 1100),
    ],
)
def test_escalation_inputs_are_checked(db_session, reason, summary):
    session_id = live_session(db_session, "R002", at(11))
    with pytest.raises(AppError):
        followups.create_escalation(
            db_session, at(11), session_id=session_id, reason_code=reason, summary=summary
        )


def test_market_insight_is_kept_and_never_an_order(db_session):
    """CS19: a competitor promotion is noted; nothing else changes."""
    session_id = live_session(db_session, "R002", at(11))
    view = followups.record_market_insight(
        db_session,
        at(11),
        session_id=session_id,
        category=MarketInsightCategory.COMPETITOR_PROMOTION,
        note="A competitor has a buy-2-get-1 offer on coconut oil.",
    )
    row = db_session.scalar(
        select(MarketInsight).where(MarketInsight.insight_id == view.insight_id)
    )
    assert row.category == "COMPETITOR_PROMOTION"


def test_unknown_market_insight_category_is_a_clean_error(db_session):
    session_id = live_session(db_session, "R002", at(11))
    with pytest.raises(AppError) as exc:
        followups.record_market_insight(
            db_session, at(11), session_id=session_id, category="GOSSIP", note="hello"
        )
    assert exc.value.code == "INVALID_REASON"


def test_do_not_call_sets_the_flag_and_stops_everything_pending(db_session):
    """CS16: the flag is recorded, queued calls and scheduled callbacks are cancelled."""
    session_id = live_session(db_session, "R002", at(11))
    followups.schedule_callback(
        db_session, at(11), session_id=session_id, reason="RETAILER_REQUEST", after=time(17)
    )
    result = followups.mark_do_not_call(db_session, at(11), session_id=session_id)
    assert result.do_not_call is True
    assert result.cancelled_callbacks == 1
    assert result.cancelled_jobs >= 1
    pref = db_session.get(RetailerPreference, "R002")
    assert pref.do_not_call is True
    assert db_session.scalar(select(Callback.status)) == "CANCELLED"
    assert "CANCELLED" in db_session.scalars(select(CallJob.status)).all()


def test_do_not_call_then_a_new_campaign_skips_the_retailer(db_session, settings):
    session_id = live_session(db_session, "R003", at(11))
    followups.mark_do_not_call(db_session, at(11), session_id=session_id)
    view = campaigns.create_campaign(
        db_session,
        at(11),
        name="again",
        retailer_ids=["R003"],
        window_start=at(9).now(),
        window_end=at(23).now(),
    )
    result = campaigns.start_campaign(db_session, at(11), view.campaign_id, settings)
    assert result.enqueued == []
    assert "DO_NOT_CALL" in result.skipped[0].reasons
