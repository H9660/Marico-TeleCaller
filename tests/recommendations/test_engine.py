"""Pure recommendation rules (ADR-006): thresholds, ordering, slots, and the stock rule."""

from datetime import date, time
from decimal import Decimal

import pytest

from app.catalogue.schemas import ProductInfo
from app.inventory.schemas import Availability, StockCheck
from app.recommendations.cross_sell import load_cross_sell_map
from app.recommendations.engine import EngineInput, _due, orderable_units, recommend
from app.recommendations.schemas import RecommendationConfig, RecommendationKind
from app.retailers.schemas import (
    PurchaseSummary,
    RetailerContext,
    RetailerPreferences,
    RetailerProfile,
)

CONFIG = RecommendationConfig()


def _product(sku, brand="Parachute", name="Parachute Coconut Oil", moq=1, pack="500 ml"):
    return ProductInfo(
        sku_id=sku,
        brand=brand,
        product_name=name,
        pack_size=pack,
        category="Coconut oil",
        mrp_inr=Decimal("100"),
        distributor_billing_price_inr=Decimal("80"),
        selling_unit="piece",
        moq_units=moq,
        pack_base_quantity=Decimal(500),
        pack_dimension="volume",
    )


def _history(sku, *, last=6, avg=6, days=30, order_date=date(2026, 10, 21)):
    return PurchaseSummary(
        sku_id=sku,
        last_order_date=order_date,
        last_order_quantity_units=last,
        previous_order_quantity_units=last,
        average_monthly_quantity_units=avg,
        days_since_last_order=days,
    )


def _stock(sku, units, distributor="D001"):
    status = Availability.OUT_OF_STOCK if units == 0 else Availability.AVAILABLE
    return StockCheck(
        distributor_id=distributor, sku_id=sku, availability=status, available_units=units
    )


def _context(history, opportunity="No clear opportunity", segment="Medium", brands=()):
    return RetailerContext(
        retailer=RetailerProfile(
            retailer_id="R900",
            display_name="Test",
            city="Pune",
            state="MH",
            preferred_language="Hindi",
            outlet_type="Kirana",
            segment=segment,
            estimated_monthly_sales_inr=10000,
        ),
        distributor_id="D001",
        preferences=RetailerPreferences(
            calling_window_start=time(10),
            calling_window_end=time(12),
            preferred_brands=list(brands),
            purchase_frequency_days=30,
            typical_order_value_inr=1000,
            cross_sell_opportunity=opportunity,
            do_not_call=False,
        ),
        purchase_history=history,
        as_of=date(2026, 11, 20),
    )


def _input(context, products, stock, **kwargs):
    return EngineInput(
        context=context,
        products={p.sku_id: p for p in products},
        stock=stock,
        cmap=load_cross_sell_map(),
        config=CONFIG,
        limit=kwargs.pop("limit", 3),
        **kwargs,
    )


# --- due-ness ----------------------------------------------------------------------------


def test_cycle_and_threshold_boundary():
    """Cycle = 30 x 6 / 6 = 30 days. Due at exactly 0.8 x 30 = 24 days, not at 23."""
    assert _due(_history("P001", days=23), CONFIG) is None
    verdict = _due(_history("P001", days=24), CONFIG)
    assert verdict is not None and verdict[0] == Decimal(30)


def test_future_dated_or_never_ordered_is_not_due():
    assert _due(_history("P001", days=-5), CONFIG) is None
    assert _due(_history("P001", last=0, days=90), CONFIG) is None


def test_most_overdue_first_then_preferred_brand():
    overdue = _history("P001", days=60)  # ratio 2.0
    less_overdue_preferred = _history("P002", days=30)  # ratio 1.0, brand preferred
    products = [_product("P001"), _product("P002", brand="Nihar")]
    stock = {"P001": _stock("P001", 50), "P002": _stock("P002", 50)}
    result = recommend(
        _input(_context([less_overdue_preferred, overdue], brands=["Nihar"]), products, stock)
    )
    assert [i.sku_id for i in result.items] == ["P001", "P002"]


def test_brand_breaks_a_tie_in_overdue_ratio():
    products = [_product("P001", brand="Parachute"), _product("P002", brand="Nihar")]
    stock = {"P001": _stock("P001", 50), "P002": _stock("P002", 50)}
    histories = [_history("P001", days=30), _history("P002", days=30)]
    result = recommend(_input(_context(histories, brands=["Nihar"]), products, stock))
    assert [i.sku_id for i in result.items] == ["P002", "P001"]


# --- quantities and stock ----------------------------------------------------------------


def test_suggested_quantity_is_expected_use_capped_at_stock_and_moq():
    products = [_product("P001", moq=2)]
    # last == average keeps the cycle at 30 days, so each product is due at 30 days.
    cases = [
        (_history("P001", last=6, avg=6), 50, 6),  # 6 x 30 / 30
        (_history("P001", last=1, avg=1), 50, 2),  # below MOQ: raised to MOQ
        (_history("P001", last=30, avg=30), 4, 4),  # capped at available stock
    ]
    for history, stock_units, expected in cases:
        result = recommend(
            _input(_context([history]), products, {"P001": _stock("P001", stock_units)})
        )
        assert [i.sku_id for i in result.items] == ["P001"]
        assert result.items[0].suggested_quantity == expected
        assert result.items[0].quantity_is_suggestion_only is True


def test_out_of_stock_is_never_offered_as_orderable():
    products = [_product("P001")]
    result = recommend(_input(_context([_history("P001")]), products, {"P001": _stock("P001", 0)}))
    assert result.items == []


def test_below_moq_stock_is_not_offered():
    products = [_product("P001", moq=5)]
    assert orderable_units("P001", products[0], {"P001": _stock("P001", 4)}) == 0
    assert orderable_units("P001", products[0], {"P001": _stock("P001", 5)}) == 5


def test_out_of_stock_due_item_is_replaced_by_an_in_stock_substitute():
    products = [_product("P002", pack="200 ml"), _product("P017", brand="Nihar", pack="200 ml")]
    stock = {"P002": _stock("P002", 0), "P017": _stock("P017", 40)}
    result = recommend(_input(_context([_history("P002")]), products, stock))
    (item,) = result.items
    assert (item.kind, item.sku_id, item.replaces_sku_id) == (
        RecommendationKind.SUBSTITUTE,
        "P017",
        "P002",
    )
    assert item.reason_code == "OUT_OF_STOCK_SUBSTITUTE"


def test_substitute_already_in_the_order_is_not_offered_again():
    products = [_product("P002", pack="200 ml"), _product("P017", brand="Nihar", pack="200 ml")]
    stock = {"P002": _stock("P002", 0), "P017": _stock("P017", 40)}
    result = recommend(
        _input(_context([_history("P002")]), products, stock, draft_skus=frozenset({"P017"}))
    )
    assert result.items == []


# --- cross-sell and upsell ---------------------------------------------------------------


def test_no_clear_opportunity_means_no_cross_sell_at_all():
    products = [_product("P006", brand="Saffola", name="Saffola Gold", pack="1 litre")]
    stock = {"P006": _stock("P006", 20)}
    result = recommend(
        _input(_context([_history("P001")], opportunity="No clear opportunity"), products, stock)
    )
    assert result.cross_sell_suppressed == "NO_CLEAR_OPPORTUNITY"
    assert all(
        i.kind not in (RecommendationKind.CROSS_SELL, RecommendationKind.UPSELL)
        for i in result.items
    )


def test_cooldown_skips_cross_sell_but_keeps_replenishment():
    products = [
        _product("P001"),
        _product("P006", brand="Saffola", name="Saffola Gold", pack="1 litre"),
    ]
    stock = {"P001": _stock("P001", 50), "P006": _stock("P006", 20)}
    context = _context([_history("P001", days=40)], opportunity="Saffola Gold replenishment")
    result = recommend(_input(context, products, stock, cross_sell_cooldown=True))
    assert result.cross_sell_suppressed == "COOLDOWN"
    assert [i.kind for i in result.items] == [RecommendationKind.REPLENISHMENT]


def test_disabled_cross_sell_is_reported():
    result = recommend(_input(_context([]), [], {}, include_cross_sell=False))
    assert result.cross_sell_suppressed == "DISABLED"


def test_cross_sell_limited_to_one_and_skipped_for_bought_products():
    products = [
        _product("P001"),
        _product("P006", brand="Saffola", name="Saffola Gold", pack="1 litre"),
        _product("P007", brand="Saffola", name="Saffola Gold", pack="5 litre"),
    ]
    stock = {sku: _stock(sku, 30) for sku in ("P001", "P006", "P007")}
    context = _context([_history("P001", days=5)], opportunity="Saffola Gold replenishment")
    result = recommend(_input(context, products, stock, limit=5))
    cross = [i for i in result.items if i.kind != RecommendationKind.REPLENISHMENT]
    assert len(cross) == 1
    assert cross[0].sku_id in {"P006", "P007"}


def test_replenishment_keeps_a_slot_when_the_limit_is_small():
    """limit=2 with a due item and a cross-sell: both appear, replenishment first."""
    products = [
        _product("P001"),
        _product("P006", brand="Saffola", name="Saffola Gold", pack="1 litre"),
    ]
    stock = {"P001": _stock("P001", 50), "P006": _stock("P006", 20)}
    context = _context([_history("P001", days=40)], opportunity="Saffola Gold replenishment")
    result = recommend(_input(context, products, stock, limit=2))
    assert [i.kind for i in result.items] == [
        RecommendationKind.REPLENISHMENT,
        RecommendationKind.CROSS_SELL,
    ]


def test_draft_items_are_never_suggested():
    products = [_product("P001")]
    result = recommend(
        _input(
            _context([_history("P001")]),
            products,
            {"P001": _stock("P001", 50)},
            draft_skus=frozenset({"P001"}),
        )
    )
    assert result.items == []


def test_segment_limits_apply_to_basket_upsells():
    products = [_product("P001"), _product("P003", pack="1 litre")]
    stock = {"P001": _stock("P001", 50), "P003": _stock("P003", 50)}
    context_low = _context(
        [_history("P001", days=5)], segment="Low", opportunity="Parachute 200 ml to 500 ml trade-up"
    )
    context_high = _context(
        [_history("P001", days=5)],
        segment="High",
        opportunity="Parachute 200 ml to 500 ml trade-up",
    )
    low = recommend(_input(context_low, products, stock, limit=5))
    high = recommend(_input(context_high, products, stock, limit=5))
    assert "P003" in {i.sku_id for i in high.items}
    assert "P003" not in {i.sku_id for i in low.items}


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_never_exceeds_the_limit(limit):
    products = [_product(f"P00{n}") for n in range(1, 4)]
    stock = {p.sku_id: _stock(p.sku_id, 50) for p in products}
    histories = [_history(p.sku_id, days=40) for p in products]
    result = recommend(_input(_context(histories), products, stock, limit=limit))
    assert len(result.items) <= limit
