"""Recommendations against the workbook (M6 acceptance)."""

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.inventory.models import DistributorInventory
from app.recommendations.schemas import RecommendationKind
from app.recommendations.service import get_recommendations
from app.retailers.models import Retailer

pytestmark = pytest.mark.db

GOLDEN = Path(__file__).parent / "golden"
GOLDEN_RETAILERS = ["R001", "R002", "R003", "R004", "R005"]


def test_no_suggestion_is_ever_out_of_stock_across_all_100_retailers(db_session, fixed_clock):
    """Plan M6 property: never a 0-stock SKU at the mapped distributor."""
    checked = 0
    for retailer_id in db_session.scalars(select(Retailer.retailer_id)):
        result = get_recommendations(db_session, fixed_clock, retailer_id)
        for item in result.items:
            row = db_session.get(DistributorInventory, (result.distributor_id, item.sku_id))
            assert row is not None and row.available_stock_units > 0, (retailer_id, item.sku_id)
            assert item.available_stock_units == row.available_stock_units
            if item.suggested_quantity is not None:
                assert 0 < item.suggested_quantity <= row.available_stock_units
            checked += 1
    assert checked > 100  # the workbook produces a real volume of suggestions


def test_recommendations_are_deterministic_for_a_pinned_date(db_session, fixed_clock):
    first = get_recommendations(db_session, fixed_clock, "R003")
    assert all(get_recommendations(db_session, fixed_clock, "R003") == first for _ in range(3))


@pytest.mark.parametrize("retailer_id", GOLDEN_RETAILERS)
def test_golden_outputs_for_five_fixed_retailers(db_session, fixed_clock, retailer_id):
    """Regenerate with REGENERATE_GOLDEN=1 only after a reviewed rule change."""
    import os

    actual = get_recommendations(db_session, fixed_clock, retailer_id).model_dump(mode="json")
    path = GOLDEN / f"{retailer_id}.json"
    if os.environ.get("REGENERATE_GOLDEN") == "1":
        path.write_text(json.dumps(actual, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == actual


def test_no_clear_opportunity_retailer_gets_no_cross_sell(db_session, fixed_clock):
    result = get_recommendations(db_session, fixed_clock, "R002")  # "No clear opportunity"
    assert result.cross_sell_suppressed == "NO_CLEAR_OPPORTUNITY"
    assert {i.kind for i in result.items} <= {
        RecommendationKind.REPLENISHMENT,
        RecommendationKind.SUBSTITUTE,
    }


def test_selling_paused_refuses_every_suggestion(db_session, fixed_clock):
    with pytest.raises(AppError) as exc:
        get_recommendations(db_session, fixed_clock, "R003", selling_paused=True)
    assert exc.value.code == "SELLING_PAUSED"
    assert exc.value.http_status == 409 and exc.value.retryable is False


def test_cooldown_applies_to_cross_sell_only(db_session, fixed_clock):
    result = get_recommendations(db_session, fixed_clock, "R003", cross_sell_cooldown=True)
    assert result.cross_sell_suppressed == "COOLDOWN"
    assert all(i.kind == RecommendationKind.REPLENISHMENT for i in result.items)


def test_unknown_retailer(db_session, fixed_clock):
    with pytest.raises(AppError) as exc:
        get_recommendations(db_session, fixed_clock, "R999")
    assert exc.value.code == "RETAILER_NOT_FOUND"
