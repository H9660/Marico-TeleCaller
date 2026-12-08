"""Eligibility and priority (FR-01, NFR-33). Pure functions, no database."""

from datetime import date, time
from decimal import Decimal

import pytest

from app.campaigns.eligibility import (
    EligibilityFacts,
    Ineligible,
    call_priority,
    ineligible_reasons,
)
from app.recommendations.schemas import RecommendationConfig
from app.retailers.schemas import (
    PurchaseSummary,
    RetailerContext,
    RetailerPreferences,
    RetailerProfile,
)


def _facts(**overrides):
    base = dict(
        do_not_call=False,
        attempts_made=0,
        called_today=False,
        in_window=True,
        window_override=False,
    )
    base.update(overrides)
    return EligibilityFacts(**base)


def test_eligible_retailer_has_no_reasons():
    assert ineligible_reasons(_facts(), 3, check_window=True) == []


def test_do_not_call_is_never_overridable():
    facts = _facts(do_not_call=True, window_override=True, in_window=False)
    assert ineligible_reasons(facts, 3, check_window=True) == [Ineligible.DO_NOT_CALL]


def test_attempt_limit_is_inclusive_at_three():
    assert ineligible_reasons(_facts(attempts_made=2), 3, check_window=False) == []
    assert ineligible_reasons(_facts(attempts_made=3), 3, check_window=False) == [
        Ineligible.MAX_ATTEMPTS_REACHED
    ]


def test_called_today_blocks_first_outreach():
    assert ineligible_reasons(_facts(called_today=True), 3, check_window=False) == [
        Ineligible.ALREADY_CALLED_TODAY
    ]


def test_window_can_be_overridden_by_the_operator_but_not_dnc():
    outside = _facts(in_window=False)
    assert Ineligible.OUTSIDE_CALLING_WINDOW in ineligible_reasons(outside, 3, check_window=True)
    assert (
        ineligible_reasons(_facts(in_window=False, window_override=True), 3, check_window=True)
        == []
    )
    assert ineligible_reasons(outside, 3, check_window=False) == []


def _context(history, frequency=30):
    return RetailerContext(
        retailer=RetailerProfile(
            retailer_id="R900",
            display_name="x",
            city="x",
            state="x",
            preferred_language="Hindi",
            outlet_type="Kirana",
            segment="Medium",
            estimated_monthly_sales_inr=1,
        ),
        distributor_id="D001",
        preferences=RetailerPreferences(
            calling_window_start=time(10),
            calling_window_end=time(12),
            preferred_brands=[],
            purchase_frequency_days=frequency,
            typical_order_value_inr=1,
            cross_sell_opportunity="No clear opportunity",
            do_not_call=False,
        ),
        purchase_history=history,
        as_of=date(2026, 11, 20),
    )


def _history(sku, days, last=6, avg=6):
    return PurchaseSummary(
        sku_id=sku,
        last_order_date=date(2026, 11, 1),
        last_order_quantity_units=last,
        previous_order_quantity_units=last,
        average_monthly_quantity_units=avg,
        days_since_last_order=days,
    )


def test_priority_is_highest_overdue_ratio_then_retailer_due():
    config = RecommendationConfig()
    context = _context([_history("P001", days=60), _history("P002", days=10)], frequency=30)
    priority = call_priority(context, config)
    assert priority.overdue == Decimal(2)  # 60 days / 30-day cycle
    # The most recent order was 10 days ago, which is less than the 30-day frequency.
    assert priority.retailer_due is False


@pytest.mark.parametrize(("days", "expected"), [(10, False), (30, True), (45, True)])
def test_retailer_due_uses_the_most_recent_order(days, expected):
    context = _context([_history("P001", days=days), _history("P002", days=90)], frequency=30)
    assert call_priority(context, RecommendationConfig()).retailer_due is expected


def test_no_history_means_zero_priority():
    priority = call_priority(_context([]), RecommendationConfig())
    assert (priority.overdue, priority.retailer_due) == (Decimal(0), False)


def test_future_dated_history_does_not_raise_priority():
    priority = call_priority(_context([_history("P001", days=-5)]), RecommendationConfig())
    assert priority.overdue == Decimal(0)
    assert priority.retailer_due is False


def test_higher_overdue_sorts_first():
    config = RecommendationConfig()
    late = call_priority(_context([_history("P001", days=90)]), config)
    early = call_priority(_context([_history("P001", days=30)]), config)
    assert sorted([early, late], key=lambda p: p.sort_key())[0] is late
