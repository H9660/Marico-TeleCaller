"""M3 mock-data tests: situations the supplied workbook does not contain.

Synthetic rows are inserted inside the rolled-back `db_session`, so the seeded workbook
data is never changed.
"""

from datetime import date, time
from decimal import Decimal

import pytest

from app.catalogue.matching import match_products
from app.catalogue.models import Product
from app.catalogue.packs import parse_pack_size
from app.catalogue.schemas import ProductInfo
from app.catalogue.service import find_products
from app.inventory.schemas import Availability
from app.inventory.service import check_stock_for_retailer, get_distributor_stock
from app.retailers.models import PurchaseHistory, Retailer, RetailerPreference
from app.retailers.service import get_retailer_context


def _add_retailer(session, retailer_id: str, distributor_id: str, brands: list[str]) -> None:
    session.add(
        Retailer(
            retailer_id=retailer_id,
            retailer_name="Mock New Store",
            city="Pune",
            state="Maharashtra",
            preferred_language="Marathi",
            outlet_type="Kirana",
            retailer_segment="Low",
            distributor_id=distributor_id,
            synthetic_contact_id="TEST-9999",
            estimated_monthly_sales_inr=5000,
        )
    )
    session.flush()
    session.add(
        RetailerPreference(
            retailer_id=retailer_id,
            calling_window_start=time(10),
            calling_window_end=time(12),
            preferred_language="Marathi",
            preferred_brands=brands,
            purchase_frequency_days=30,
            typical_order_value_inr=1000,
            cross_sell_opportunity="No clear opportunity",
            do_not_call=False,
        )
    )
    session.flush()


@pytest.mark.db
def test_new_retailer_without_purchase_history(db_session, fixed_clock):
    """A first-time retailer has no history: the context is still valid, just empty."""
    _add_retailer(db_session, "R901", "D001", brands=[])
    context = get_retailer_context(db_session, "R901", fixed_clock)
    assert context.purchase_history == []
    assert context.preferences.preferred_brands == []
    assert context.distributor_id == "D001"


@pytest.mark.db
def test_retailer_mapped_to_distributor_without_any_stock_rows(db_session):
    """A new distributor with no inventory rows: nothing is orderable; nothing crashes."""
    _add_retailer(db_session, "R902", "D099", brands=["Parachute"])
    check = check_stock_for_retailer(db_session, "R902", "P001", 1)
    assert check.distributor_id == "D099"
    assert check.availability == Availability.NOT_STOCKED
    assert get_distributor_stock(db_session, "D099") == {}


@pytest.mark.db
def test_order_date_in_the_future_is_reported_not_hidden(db_session, fixed_clock):
    """Bad upstream data (order dated after 'today') gives a negative recency, not a crash.

    The recommendation service (M6) must treat negative values as 'just ordered'.
    """
    _add_retailer(db_session, "R903", "D001", brands=[])
    db_session.add(
        PurchaseHistory(
            transaction_id="TMOCK1",
            retailer_id="R903",
            sku_id="P001",
            order_date=date(2026, 11, 25),  # 5 days after the pinned clock
            last_order_quantity_units=4,
            previous_order_quantity_units=4,
            average_monthly_quantity_units=4,
            days_since_last_order_at_snapshot=0,
        )
    )
    db_session.flush()
    (entry,) = get_retailer_context(db_session, "R903", fixed_clock).purchase_history
    assert entry.days_since_last_order == -5


@pytest.mark.db
def test_newly_added_catalogue_product_is_matchable_without_code_changes(db_session):
    """Matching is data-driven: a new SKU is found from its catalogue name alone."""
    db_session.add(
        Product(
            sku_id="P901",
            brand="Parachute",
            product_name="Parachute Gold Coconut Oil",
            pack_size="2 litre",
            category="Coconut oil",
            mrp_inr=Decimal("800"),
            distributor_billing_price_inr=Decimal("640"),
            selling_unit="piece",
            moq_units=1,
        )
    )
    db_session.flush()
    result = find_products(db_session, "Parachute 2 litre")
    assert [c.sku_id for c in result.candidates] == ["P901"]
    assert result.requested_pack_available is True


def test_mass_packs_match_across_units():
    """'2000 g' and '2 kg' are the same pack; volume and mass never mix."""
    pack = parse_pack_size("2 kg")
    product = ProductInfo(
        sku_id="P902",
        brand="Saffola",
        product_name="Saffola Oats",
        pack_size="2 kg",
        category="Foods",
        mrp_inr=Decimal("600"),
        distributor_billing_price_inr=Decimal("480"),
        selling_unit="piece",
        moq_units=1,
        pack_base_quantity=pack.base_quantity,
        pack_dimension=pack.dimension,
    )
    assert [c.sku_id for c in match_products([product], "saffola oats 2000 g").candidates] == [
        "P902"
    ]
    no_match = match_products([product], "saffola oats 2 litre")
    assert no_match.requested_pack_available is False
