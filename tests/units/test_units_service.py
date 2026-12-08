import pytest
from sqlalchemy import text

from app.core.errors import AppError
from app.retailers.service import get_last_order_quantities
from app.units.schemas import ClarificationReason, UnitResolution
from app.units.service import interpret_line_for_retailer, resolve_quantity_unit

pytestmark = pytest.mark.db


def _catalogue_fingerprint(session):
    return session.execute(
        text("SELECT md5(string_agg(p::text, '|' ORDER BY p::text)) FROM products p")
    ).scalar_one()


def test_last_order_quantities_come_from_history(db_session):
    last = get_last_order_quantities(db_session, "R001")
    assert len(last) == 10
    assert last["P007"] == 6  # T00001


def test_same_as_last_time_uses_the_retailers_own_history(db_session):
    result = resolve_quantity_unit(db_session, "R001", "P007", quantity_text="same as last time")
    assert (result.canonical_quantity, result.unit_resolution) == (
        6,
        UnitResolution.SAME_AS_LAST_TIME,
    )


def test_sku_never_bought_has_no_last_time(db_session):
    result = resolve_quantity_unit(db_session, "R001", "P001", quantity_text="pichhli baar jitna")
    assert result.reason_code == ClarificationReason.NO_PREVIOUS_ORDER


def test_retailer_stated_box_content_is_never_stored(db_session):
    """ADR-007: a retailer-stated mapping applies to this call only."""
    before = _catalogue_fingerprint(db_session)
    result = resolve_quantity_unit(
        db_session, "R002", "P001", quantity_text="2 boxes", retailer_stated_units_per_pack=24
    )
    assert result.canonical_quantity == 48
    assert _catalogue_fingerprint(db_session) == before
    again = resolve_quantity_unit(db_session, "R002", "P001", quantity_text="2 boxes")
    assert again.reason_code == ClarificationReason.UNIT_MAPPING_NOT_FOUND


def test_unknown_sku_and_retailer_raise(db_session):
    with pytest.raises(AppError) as sku_error:
        resolve_quantity_unit(db_session, "R001", "P999", quantity_text="10")
    with pytest.raises(AppError) as retailer_error:
        resolve_quantity_unit(db_session, "R999", "P001", quantity_text="10")
    assert sku_error.value.code == "UNKNOWN_SKU"
    assert retailer_error.value.code == "RETAILER_NOT_FOUND"


def test_whole_line_for_a_retailer(db_session):
    result = interpret_line_for_retailer(db_session, "R002", "Parachute 500 ml ke das")
    assert (result.sku_id, result.canonical_quantity) == ("P001", 10)
