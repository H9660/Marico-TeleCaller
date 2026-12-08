"""Atomic stock allocation (ADR-008, D-12): all lines or nothing."""

import pytest

from app.core.errors import AppError
from app.inventory.models import DistributorInventory
from app.inventory.service import allocate, release

pytestmark = pytest.mark.db


def _stock(session, sku, distributor="D001"):
    return session.get(DistributorInventory, (distributor, sku)).available_stock_units


def test_allocation_takes_every_line(db_session):
    before = (_stock(db_session, "P001"), _stock(db_session, "P002"))
    assert allocate(db_session, "D001", {"P001": 10, "P002": 4}) == []
    assert (_stock(db_session, "P001"), _stock(db_session, "P002")) == (
        before[0] - 10,
        before[1] - 4,
    )


def test_one_short_line_takes_nothing(db_session):
    """P001 could be covered, but P007 cannot: neither is taken."""
    before = _stock(db_session, "P001")
    shortfalls = allocate(db_session, "D001", {"P001": 10, "P007": 99})
    assert [(s.sku_id, s.requested_units, s.available_units) for s in shortfalls] == [
        ("P007", 99, 7)
    ]
    assert _stock(db_session, "P001") == before


def test_sku_with_no_row_is_a_shortfall_with_zero(db_session):
    shortfalls = allocate(db_session, "D001", {"P999": 1})
    assert (shortfalls[0].sku_id, shortfalls[0].available_units) == ("P999", 0)


def test_release_gives_units_back(db_session):
    before = _stock(db_session, "P001")
    allocate(db_session, "D001", {"P001": 10})
    release(db_session, "D001", {"P001": 10})
    assert _stock(db_session, "P001") == before


@pytest.mark.parametrize("bad", [0, -1, 2.5])
def test_invalid_quantities_are_rejected(db_session, bad):
    with pytest.raises(AppError) as exc:
        allocate(db_session, "D001", {"P001": bad})
    assert exc.value.code == "INVALID_QUANTITY"


def test_empty_request_changes_nothing(db_session):
    assert allocate(db_session, "D001", {}) == []
    release(db_session, "D001", {})
