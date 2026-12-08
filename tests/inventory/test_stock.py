"""Stock checks against the retailer's mapped distributor (FR-10, ADR-008)."""

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.inventory.models import DistributorInventory
from app.inventory.schemas import Availability
from app.inventory.service import check_stock, check_stock_for_retailer, get_distributor_stock
from app.retailers.models import Retailer

pytestmark = pytest.mark.db


def _a_retailer_of(session, distributor_id: str) -> str:
    return session.scalar(
        select(Retailer.retailer_id)
        .where(Retailer.distributor_id == distributor_id)
        .order_by(Retailer.retailer_id)
        .limit(1)
    )


def test_same_sku_depends_on_the_retailers_distributor(db_session):
    """P006 is out of stock at D005 but available at D001: the mapping decides."""
    at_d005 = check_stock_for_retailer(db_session, _a_retailer_of(db_session, "D005"), "P006")
    at_d001 = check_stock_for_retailer(db_session, _a_retailer_of(db_session, "D001"), "P006")

    assert (at_d005.distributor_id, at_d005.availability) == ("D005", Availability.OUT_OF_STOCK)
    assert (at_d001.distributor_id, at_d001.availability) == ("D001", Availability.AVAILABLE)
    assert not at_d005.orderable and at_d001.orderable


def test_request_above_stock_is_insufficient_never_accepted(db_session):
    stock = db_session.get(DistributorInventory, ("D001", "P007")).available_stock_units  # 7
    exact = check_stock(db_session, "D001", "P007", stock)
    over = check_stock(db_session, "D001", "P007", stock + 1)

    assert exact.availability == Availability.AVAILABLE
    assert over.availability == Availability.INSUFFICIENT_STOCK
    assert over.available_units == stock
    assert over.requested_units == stock + 1


def test_availability_comes_from_units_not_the_text_label(db_session):
    row = db_session.get(DistributorInventory, ("D001", "P001"))
    row.available_stock_units = 0  # label still says "Available"
    db_session.flush()
    check = check_stock(db_session, "D001", "P001")
    assert check.availability == Availability.OUT_OF_STOCK
    assert check.stock_status == "Available"


def test_snapshot_date_is_reported(db_session):
    check = check_stock(db_session, "D001", "P001")
    assert check.snapshot_at.isoformat() == "2026-11-20"
    assert check.stock_status == "Available"


def test_missing_row_is_not_stocked(db_session):
    check = check_stock(db_session, "D001", "P999")
    assert check.availability == Availability.NOT_STOCKED
    assert check.available_units == 0


@pytest.mark.parametrize("bad", [0, -3, 2.5, True, "5"])
def test_invalid_quantities_are_rejected(db_session, bad):
    with pytest.raises(AppError) as exc:
        check_stock(db_session, "D001", "P001", bad)
    assert exc.value.code == "INVALID_QUANTITY"


def test_unknown_retailer_cannot_check_stock(db_session):
    with pytest.raises(AppError) as exc:
        check_stock_for_retailer(db_session, "R999", "P001")
    assert exc.value.code == "RETAILER_NOT_FOUND"


def test_bulk_distributor_stock_in_one_query(db_session, count_queries):
    with count_queries() as counter:
        stock = get_distributor_stock(db_session, "D002")
    assert counter.n == 1
    assert len(stock) == 20
    out = sorted(s for s, c in stock.items() if c.availability == Availability.OUT_OF_STOCK)
    assert out == ["P005", "P009", "P017", "P019"]


def test_bulk_stock_for_selected_skus_includes_unstocked(db_session):
    stock = get_distributor_stock(db_session, "D001", {"P001", "P999"})
    assert stock["P001"].availability == Availability.AVAILABLE
    assert stock["P999"].availability == Availability.NOT_STOCKED
