"""Whole order lines: product + pack + quantity (FR-09, CS07, CS11, CS12, NFR-17, A-3)."""

import pytest

from app.units.interpret import interpret_order_line
from app.units.schemas import ClarificationReason as R
from app.units.schemas import UnitResolution


def _line(catalogue, text, **kwargs):
    return interpret_order_line(catalogue, text, **kwargs)


@pytest.mark.parametrize(
    ("text", "sku", "qty"),
    [
        ("Parachute 500 ml ke das", "P001", 10),
        ("Parachute 500 ml ke 15 pieces", "P001", 15),
        ("पैराशूट 500 ml के पंद्रह", "P001", 15),
        ("Saffola Gold 5 litre ke 2", "P007", 2),
        ("masala oats do darjan", "P011", 24),
        ("Livon serum chhota pachchis", "P013", 25),
        ("set wet deo 6 piece", "P015", 6),
    ],
)
def test_resolved_lines(catalogue, text, sku, qty):
    result = _line(catalogue, text)
    assert result.resolved, result
    assert (result.sku_id, result.canonical_quantity) == (sku, qty)


def test_ten_litres_saffola_gold_is_ten_one_litre_packs(catalogue):
    """Plan A-3 / workbook README: '10 litres' of Saffola Gold = 10 x 1-litre pack."""
    result = _line(catalogue, "10 litre Saffola Gold bhej dena")
    assert (result.sku_id, result.canonical_quantity, result.canonical_unit) == (
        "P006",
        10,
        "1-litre pack",
    )
    assert result.unit_resolution == UnitResolution.MEASURE_CONVERTED
    assert result.requires_read_back


def test_litres_follow_usual_larger_pack_only_by_asking(catalogue):
    """If the retailer usually buys the 5 L pack, '10 litre' could mean 2 x 5 L: ask."""
    result = _line(catalogue, "10 litre Saffola Gold", last_orders={"P007": 3})
    assert result.reason_code == R.VOLUME_PACK_AMBIGUOUS
    assert {c.sku_id for c in result.candidates} == {"P006", "P007"}


def test_litres_with_unit_pack_history_still_use_unit_pack(catalogue):
    result = _line(catalogue, "10 litre Saffola Gold", last_orders={"P006": 4})
    assert (result.sku_id, result.canonical_quantity) == ("P006", 10)


def test_cut_off_saffola_five_is_not_acted_on(catalogue):
    """NFR-17: 'Saffola 5...' could be a 5 L pack or 5 bottles; nothing is assumed."""
    assert _line(catalogue, "Saffola 5...").reason_code == R.INCOMPLETE_UTTERANCE
    assert _line(catalogue, "Saffola 5", utterance_complete=False).reason_code == (
        R.INCOMPLETE_UTTERANCE
    )


def test_bare_number_with_pack_choice_is_sku_ambiguous(catalogue):
    result = _line(catalogue, "Saffola Gold 5")
    assert result.reason_code == R.SKU_AMBIGUOUS
    assert [c.sku_id for c in result.candidates] == ["P006", "P007"]


def test_small_bottle_is_sku_ambiguous(catalogue):
    """CS12."""
    result = _line(catalogue, "Parachute small bottle 10")
    assert result.reason_code == R.SKU_AMBIGUOUS
    assert [c.sku_id for c in result.candidates] == ["P002", "P004", "P005"]


def test_boxes_ask_for_pieces(catalogue):
    """CS07 / surprise scenario: '10 boxes instead of 10 pieces'."""
    boxes = _line(catalogue, "Parachute 500 ml 10 box")
    pieces = _line(catalogue, "Parachute 500 ml 10 piece")
    assert boxes.reason_code == R.UNIT_MAPPING_NOT_FOUND
    assert boxes.selling_unit == "piece"
    assert pieces.canonical_quantity == 10


def test_a_few_more_than_last_time_is_clarified(catalogue):
    """CS11."""
    result = _line(
        catalogue, "Parachute 500 ml, a few more than last time", last_orders={"P001": 12}
    )
    assert result.reason_code == R.QUANTITY_AMBIGUOUS


def test_same_as_last_time(catalogue):
    result = _line(catalogue, "Parachute 500 ml pichhli baar jitna", last_orders={"P001": 12})
    assert (result.canonical_quantity, result.unit_resolution) == (
        12,
        UnitResolution.SAME_AS_LAST_TIME,
    )


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("Parachute 2 litre 5", R.PACK_NOT_AVAILABLE),
        ("Saffola Gold 500 ml", R.PACK_NOT_AVAILABLE),
        ("kuch bhi 10", R.PRODUCT_NOT_FOUND),
        ("Saffola Gold 1 litre", R.QUANTITY_MISSING),
    ],
)
def test_other_clarifications(catalogue, text, reason):
    assert _line(catalogue, text).reason_code == reason
