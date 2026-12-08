"""M6 mock-data tests: situations the workbook does not contain."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.catalogue.models import Product
from app.inventory.models import DistributorInventory
from app.recommendations.cross_sell import load_cross_sell_map
from app.recommendations.schemas import RecommendationKind
from app.recommendations.service import get_recommendations
from app.retailers.models import PurchaseHistory, Retailer

pytestmark = pytest.mark.db


def test_future_dated_history_is_not_recommended(db_session, fixed_clock):
    """M3 finding: an order dated after 'today' must read as 'just ordered'."""
    row = db_session.scalar(
        select(PurchaseHistory).where(
            PurchaseHistory.retailer_id == "R003", PurchaseHistory.sku_id == "P001"
        )
    )
    row.order_date = date(2026, 12, 1)  # after the pinned date of 2026-11-20
    db_session.flush()
    result = get_recommendations(db_session, fixed_clock, "R003")
    assert "P001" not in {i.sku_id for i in result.items}


def test_due_product_out_of_stock_gets_a_substitute_not_a_dead_end(db_session, fixed_clock):
    """CS03: find a real due item that has a substitute, zero its stock, expect the swap."""
    cmap = load_cross_sell_map()
    for retailer_id in db_session.scalars(
        select(Retailer.retailer_id).order_by(Retailer.retailer_id)
    ):
        baseline = get_recommendations(db_session, fixed_clock, retailer_id)
        due_with_sub = [
            i
            for i in baseline.items
            if i.kind == RecommendationKind.REPLENISHMENT and cmap.substitutes_for(i.sku_id)
        ]
        if due_with_sub:
            break
    else:
        pytest.fail("the workbook should contain a due product with a substitute")

    target = due_with_sub[0]
    row = db_session.get(DistributorInventory, (baseline.distributor_id, target.sku_id))
    row.available_stock_units = 0
    db_session.flush()
    after = get_recommendations(db_session, fixed_clock, retailer_id)
    swapped = [i for i in after.items if i.replaces_sku_id == target.sku_id]
    assert swapped and swapped[0].kind == RecommendationKind.SUBSTITUTE
    assert swapped[0].sku_id in cmap.substitutes_for(target.sku_id)
    assert target.sku_id not in {i.sku_id for i in after.items}


def test_new_catalogue_product_without_stock_is_never_offered(db_session, fixed_clock):
    db_session.add(
        Product(
            sku_id="P901",
            brand="Parachute",
            product_name="Parachute Gold Coconut Oil",
            pack_size="1 litre",
            category="Coconut oil",
            mrp_inr=Decimal("400"),
            distributor_billing_price_inr=Decimal("320"),
            selling_unit="piece",
            moq_units=1,
        )
    )
    db_session.flush()
    for retailer_id in ("R001", "R002", "R003"):
        result = get_recommendations(db_session, fixed_clock, retailer_id)
        assert "P901" not in {i.sku_id for i in result.items}


def test_retailer_with_no_history_still_gets_a_valid_answer(db_session, fixed_clock):
    db_session.execute(
        PurchaseHistory.__table__.delete().where(PurchaseHistory.retailer_id == "R004")
    )
    db_session.flush()
    result = get_recommendations(db_session, fixed_clock, "R004")
    assert all(i.kind != RecommendationKind.REPLENISHMENT for i in result.items)


def test_draft_items_suppress_their_own_cross_sell(db_session, fixed_clock):
    base = get_recommendations(db_session, fixed_clock, "R003")
    cross = [i for i in base.items if i.kind != RecommendationKind.REPLENISHMENT]
    assert cross, "R003 should have a cross-sell in the baseline"
    again = get_recommendations(
        db_session, fixed_clock, "R003", draft_skus=frozenset({cross[0].sku_id})
    )
    assert cross[0].sku_id not in {i.sku_id for i in again.items}
