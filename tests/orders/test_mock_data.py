"""M5 mock-data tests: order situations the workbook does not contain."""

from decimal import Decimal

import pytest

from app.catalogue.models import Product
from app.inventory.models import DistributorInventory
from app.orders import service as orders
from app.orders.schemas import LineMode

pytestmark = pytest.mark.db


def test_sku_with_no_stock_row_at_the_distributor_is_not_stocked(db_session, fixed_clock):
    db_session.delete(db_session.get(DistributorInventory, ("D001", "P011")))
    db_session.flush()
    view = orders.create_draft(db_session, fixed_clock, "R002")
    view = orders.upsert_line(
        db_session,
        fixed_clock,
        view.draft_id,
        sku_id="P011",
        quantity=2,
        selling_unit="sachet",
        expected_version=view.version,
    )
    result = orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=view.version
    )
    assert [e.code for e in result.errors] == ["NOT_STOCKED"]


def test_minimum_order_quantity_is_enforced_at_validation(db_session, fixed_clock):
    db_session.add(
        Product(
            sku_id="P901",
            brand="Saffola",
            product_name="Saffola Bulk Pack",
            pack_size="1 litre",
            category="Edible oil",
            mrp_inr=Decimal("200"),
            distributor_billing_price_inr=Decimal("160"),
            selling_unit="1-litre pack",
            moq_units=6,
        )
    )
    db_session.add(
        DistributorInventory(
            distributor_id="D001",
            sku_id="P901",
            available_stock_units=100,
            snapshot_stock_units=100,
            stock_status="Available",
            last_updated=fixed_clock.today(),
        )
    )
    db_session.flush()
    view = orders.create_draft(db_session, fixed_clock, "R002")
    view = orders.upsert_line(
        db_session,
        fixed_clock,
        view.draft_id,
        sku_id="P901",
        quantity=4,
        selling_unit="1-litre pack",
        expected_version=view.version,
    )
    result = orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=view.version
    )
    assert result.errors[0].code == "BELOW_MOQ"
    assert result.errors[0].detail == {"moq_units": 6}

    view = orders.upsert_line(
        db_session,
        fixed_clock,
        view.draft_id,
        sku_id="P901",
        quantity=6,
        selling_unit="1-litre pack",
        expected_version=view.version,
    )
    assert orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=view.version
    ).valid


def test_add_mode_is_refused_on_a_missing_line_only_when_not_asked(db_session, fixed_clock):
    """ADD on a new line behaves like SET (nothing to add to)."""
    view = orders.create_draft(db_session, fixed_clock, "R002")
    view = orders.upsert_line(
        db_session,
        fixed_clock,
        view.draft_id,
        sku_id="P001",
        quantity=4,
        selling_unit="piece",
        expected_version=view.version,
        mode=LineMode.ADD,
    )
    assert view.lines[0].quantity == 4


def test_draft_with_all_lines_removed_is_empty_for_validation(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, "R002")
    view = orders.upsert_line(
        db_session,
        fixed_clock,
        view.draft_id,
        sku_id="P001",
        quantity=1,
        selling_unit="piece",
        expected_version=view.version,
    )
    view = orders.remove_line(
        db_session, fixed_clock, view.draft_id, "P001", expected_version=view.version
    )
    assert view.status == "DRAFT"
    result = orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=view.version
    )
    assert [e.code for e in result.errors] == ["EMPTY_DRAFT"]
