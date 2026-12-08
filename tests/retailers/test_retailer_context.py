from datetime import date, datetime, time

import pytest
from sqlalchemy import select

from app.core.clock import FixedClock
from app.core.errors import AppError
from app.retailers.models import PurchaseHistory, Retailer
from app.retailers.service import get_distributor_id, get_retailer_context

pytestmark = pytest.mark.db

WORKBOOK_FIELDS = {
    "retailer_id",
    "display_name",
    "city",
    "state",
    "preferred_language",
    "outlet_type",
    "segment",
    "estimated_monthly_sales_inr",
}


def test_context_bundle_for_r001(db_session, fixed_clock):
    context = get_retailer_context(db_session, "R001", fixed_clock)

    assert context.retailer.display_name == "Sharma Traders"
    assert context.retailer.preferred_language == "Hindi"
    assert context.distributor_id == "D001"
    assert context.preferences.do_not_call is True
    assert context.preferences.preferred_brands == ["Set Wet", "Nihar", "Saffola"]
    assert (context.preferences.calling_window_start, context.preferences.calling_window_end) == (
        time(15),
        time(17),
    )
    assert len(context.purchase_history) == 10
    assert context.as_of == date(2026, 11, 20)


def test_context_exposes_only_workbook_fields_and_no_contact_id(db_session, fixed_clock):
    context = get_retailer_context(db_session, "R002", fixed_clock)
    assert set(context.retailer.model_dump()) == WORKBOOK_FIELDS
    assert "synthetic_contact_id" not in context.model_dump_json()
    assert "TEST-0002" not in context.model_dump_json()


def test_days_since_matches_workbook_when_clock_is_at_snapshot_date(db_session, fixed_clock):
    """With the clock pinned to 2026-11-20 the computed value equals the workbook column."""
    stored = {
        (h.retailer_id, h.sku_id): h.days_since_last_order_at_snapshot
        for h in db_session.scalars(select(PurchaseHistory))
    }
    computed = {}
    for retailer_id in db_session.scalars(select(Retailer.retailer_id)):
        for h in get_retailer_context(db_session, retailer_id, fixed_clock).purchase_history:
            computed[(retailer_id, h.sku_id)] = h.days_since_last_order
    assert len(computed) == 1000
    assert computed == stored


def test_days_since_uses_the_current_date(db_session):
    """D-4: at runtime recency is today - order date, not the stored snapshot value."""
    clock = FixedClock(datetime(2026, 12, 8, 10, 0))  # 18 days after the snapshot
    context = get_retailer_context(db_session, "R001", clock)
    p007 = next(h for h in context.purchase_history if h.sku_id == "P007")
    assert p007.last_order_date == date(2026, 11, 11)
    assert p007.days_since_last_order == 9 + 18


def test_context_uses_two_queries(db_session, fixed_clock, count_queries):
    with count_queries() as counter:
        get_retailer_context(db_session, "R010", fixed_clock)
    assert counter.n == 2


def test_unknown_retailer(db_session, fixed_clock):
    with pytest.raises(AppError) as exc:
        get_retailer_context(db_session, "R999", fixed_clock)
    assert exc.value.code == "RETAILER_NOT_FOUND"
    with pytest.raises(AppError):
        get_distributor_id(db_session, "R999")


def test_distributor_mapping(db_session):
    assert get_distributor_id(db_session, "R001") == "D001"
    assert get_distributor_id(db_session, "R041") == db_session.get(Retailer, "R041").distributor_id
