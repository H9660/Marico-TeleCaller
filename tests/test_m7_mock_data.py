"""M7 mock-data tests: call situations the supplied workbook does not contain."""

from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.campaigns import service as campaigns
from app.campaigns.dialer import FakeDialer
from app.campaigns.models import CallAttempt, CallJob
from app.campaigns.worker import run_tick
from app.retailers.models import PurchaseHistory
from tests.campaigns.conftest import at
from tests.campaigns.helpers import job_for

START = at(9).now()
END = START.replace(hour=23)


@pytest.mark.db
def test_connection_failures_stop_at_the_attempt_limit(committed, settings):
    """Three failed connections use up the attempts: a fourth is never tried."""
    with committed() as session, session.begin():
        view = campaigns.create_campaign(
            session,
            at(11),
            name="x",
            retailer_ids=["R003"],
            window_start=START,
            window_end=END,
            window_override=True,
        )
        campaigns.start_campaign(session, at(11), view.campaign_id, settings)
    dialer = FakeDialer({"R003": ["CONNECT_FAILED"] * 5})
    for hour in (11, 13, 15, 17):
        run_tick(committed, at(hour, 5), settings, dialer, "w")
    assert dialer.dials_for("R003") == 3
    with committed() as session:
        assert session.scalar(select(func.count()).select_from(CallAttempt)) == 3


@pytest.mark.db
def test_retailer_with_no_purchase_history_is_still_called(db_session, settings):
    """A new retailer has nothing to rank on: priority zero, but they are still eligible."""
    db_session.execute(
        PurchaseHistory.__table__.delete().where(PurchaseHistory.retailer_id == "R004")
    )
    db_session.flush()
    view = campaigns.create_campaign(
        db_session,
        at(11),
        name="x",
        retailer_ids=["R004"],
        window_start=START,
        window_end=END,
        window_override=True,
    )
    result = campaigns.start_campaign(db_session, at(11), view.campaign_id, settings)
    assert result.enqueued == ["R004"]
    job = db_session.scalar(select(CallJob).where(CallJob.retailer_id == "R004"))
    assert job.priority == Decimal(0) and job.retailer_due is False


@pytest.mark.db
def test_two_campaigns_queued_for_one_retailer_still_mean_one_call(committed, settings):
    """Two campaigns both include R002. Only the first call happens that day."""
    with committed() as session, session.begin():
        for name in ("first", "second"):
            view = campaigns.create_campaign(
                session,
                at(11),
                name=name,
                retailer_ids=["R002"],
                window_start=START,
                window_end=END,
                window_override=True,
            )
            campaigns.start_campaign(session, at(11), view.campaign_id, settings)
    dialer = FakeDialer()
    run_tick(committed, at(11), settings, dialer, "w")
    assert dialer.dials_for("R002") == 1
    with committed() as session:
        cancelled = session.scalars(select(CallJob.note).where(CallJob.status == "CANCELLED")).all()
    assert cancelled == ["ALREADY_CALLED_TODAY"]


@pytest.mark.db
def test_job_created_outside_any_campaign_is_claimed_and_called(committed, settings):
    """Ad-hoc callbacks have no campaign. They must still be worked, and not blocked."""
    with committed() as session, session.begin():
        job_for(session, at(11), "R002")
    dialer = FakeDialer()
    # R002's calling window is 17:00-19:00, so the call happens inside it.
    run_tick(committed, at(18), settings, dialer, "w")
    assert dialer.dials_for("R002") == 1
