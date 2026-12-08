"""Quantity resolution for one SKU (ADR-007, FR-09; plan M4 acceptance)."""

import pytest

from app.units.resolver import is_measure_orderable, resolve_quantity
from app.units.schemas import ClarificationReason as R
from app.units.schemas import QuantityMode, UnitResolution


@pytest.fixture
def sku(catalogue):
    by_id = {p.sku_id: p for p in catalogue}
    return by_id.__getitem__


def test_ten_pieces_is_ten_in_the_selling_unit(sku):
    result = resolve_quantity(sku("P001"), "10 pieces")
    assert result.resolved
    assert (result.canonical_quantity, result.canonical_unit) == (10, "piece")
    assert result.unit_resolution == UnitResolution.EXPLICIT
    assert result.requires_read_back is False


def test_das_is_ten(sku):
    assert resolve_quantity(sku("P001"), "das").canonical_quantity == 10


def test_ten_boxes_is_never_converted_for_any_sku(catalogue):
    """Plan M4 / CS07: no box conversion exists, so every SKU asks."""
    for product in catalogue:
        result = resolve_quantity(product, "10 boxes")
        assert result.requires_clarification, product.sku_id
        assert result.reason_code == R.UNIT_MAPPING_NOT_FOUND
        assert result.selling_unit == product.selling_unit  # so the agent can ask "kitne ...?"


def test_box_with_retailer_stated_content_is_multiplied_and_read_back(sku):
    result = resolve_quantity(sku("P001"), "2 boxes", retailer_stated_units_per_pack=24)
    assert (result.canonical_quantity, result.unit_resolution) == (
        48,
        UnitResolution.RETAILER_STATED,
    )
    assert result.requires_read_back
    assert result.detail["units_per_pack"] == 24


@pytest.mark.parametrize("bad", [0, -24, 2.5])
def test_bad_retailer_stated_content_is_rejected(sku, bad):
    result = resolve_quantity(sku("P001"), "2 boxes", retailer_stated_units_per_pack=bad)
    assert result.reason_code == R.INVALID_QUANTITY


def test_numeric_request_form_matches_api_design(sku):
    assert resolve_quantity(sku("P001"), quantity=10, spoken_unit="piece").canonical_quantity == 10
    boxed = resolve_quantity(sku("P001"), quantity=2, spoken_unit="carton")
    assert boxed.reason_code == R.UNIT_MAPPING_NOT_FOUND


def test_explicit_spoken_unit_applies_to_a_bare_number(sku):
    result = resolve_quantity(sku("P001"), "do", spoken_unit="box")
    assert result.reason_code == R.UNIT_MAPPING_NOT_FOUND


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"quantity": 0}, R.INVALID_QUANTITY),
        ({"quantity": -3}, R.INVALID_QUANTITY),
        ({"quantity": 2.5}, R.QUANTITY_NOT_WHOLE),
        ({"quantity_text": "0"}, R.INVALID_QUANTITY),
        ({"quantity_text": "dhai piece"}, R.QUANTITY_NOT_WHOLE),
        ({"quantity_text": "aadha"}, R.QUANTITY_NOT_WHOLE),
        ({}, R.QUANTITY_MISSING),
        ({"quantity_text": "haan bhej do"}, R.QUANTITY_MISSING),
    ],
)
def test_invalid_or_missing_quantities(sku, kwargs, reason):
    result = resolve_quantity(sku("P001"), **kwargs)
    assert result.resolved is False
    assert result.reason_code == reason


# --- litres and pack sizes ----------------------------------------------------------------


def test_measure_orderable_skus_come_from_selling_unit(catalogue):
    measure_sold = sorted(p.sku_id for p in catalogue if is_measure_orderable(p))
    assert measure_sold == ["P006", "P007", "P008"]


def test_litres_convert_for_litre_packs_and_are_read_back(sku):
    result = resolve_quantity(sku("P006"), "10 litre")
    assert (result.canonical_quantity, result.canonical_unit) == (10, "1-litre pack")
    assert result.unit_resolution == UnitResolution.MEASURE_CONVERTED
    assert result.requires_read_back
    assert resolve_quantity(sku("P007"), "10 litre").canonical_quantity == 2


def test_seven_litres_of_five_litre_packs_needs_clarification(sku):
    """Plan M4: '7 litre' of a 5 L-only request -> clarification."""
    result = resolve_quantity(sku("P007"), "7 litre")
    assert result.reason_code == R.MEASURE_NOT_DIVISIBLE


def test_own_pack_size_describes_the_pack_not_the_amount(sku):
    assert resolve_quantity(sku("P001"), "500 ml ke 15").canonical_quantity == 15
    assert resolve_quantity(sku("P007"), "5 litre ke 2").canonical_quantity == 2
    # "Saffola Gold 1 litre" names the product; the count is still asked for.
    assert resolve_quantity(sku("P006"), "1 litre").reason_code == R.QUANTITY_MISSING


def test_other_size_of_a_piece_sold_sku_is_not_available(sku):
    result = resolve_quantity(sku("P001"), "2 litre")
    assert result.reason_code == R.PACK_NOT_AVAILABLE


def test_wrong_dimension_is_a_unit_mismatch(sku):
    assert resolve_quantity(sku("P006"), "2 kg").reason_code == R.UNIT_MISMATCH


# --- vague, ranges, last time -------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    ["thoda zyada", "10 ya 15", "do teen", "send a few more than last time", "about 10"],
)
def test_never_guess_vague_quantities(sku, text):
    result = resolve_quantity(sku("P001"), text, last_order_quantity=12)
    assert result.reason_code == R.QUANTITY_AMBIGUOUS


def test_same_as_last_time_uses_history_and_is_read_back(sku):
    result = resolve_quantity(sku("P001"), "pichhli baar jitna", last_order_quantity=12)
    assert (result.canonical_quantity, result.unit_resolution) == (
        12,
        UnitResolution.SAME_AS_LAST_TIME,
    )
    assert result.requires_read_back


def test_relative_to_last_time(sku):
    more = resolve_quantity(sku("P001"), "last time se 5 zyada", last_order_quantity=12)
    less = resolve_quantity(sku("P001"), "pichhli baar se 2 kam", last_order_quantity=12)
    assert (more.canonical_quantity, less.canonical_quantity) == (17, 10)
    assert more.unit_resolution == UnitResolution.RELATIVE_TO_LAST_TIME


def test_relative_below_zero_is_invalid(sku):
    result = resolve_quantity(sku("P001"), "pichhli baar se 20 kam", last_order_quantity=12)
    assert result.reason_code == R.INVALID_QUANTITY


def test_same_as_last_time_without_history(sku):
    assert resolve_quantity(sku("P001"), "same as last time").reason_code == R.NO_PREVIOUS_ORDER


def test_more_means_add_to_the_line(sku):
    result = resolve_quantity(sku("P001"), "5 aur")
    assert (result.canonical_quantity, result.mode) == (5, QuantityMode.ADD)
    assert resolve_quantity(sku("P001"), "15").mode == QuantityMode.SET


# --- cut-off speech (NFR-17) --------------------------------------------------------------


@pytest.mark.parametrize("text", ["5...", "das…"])
def test_cut_off_speech_is_never_acted_on(sku, text):
    assert resolve_quantity(sku("P006"), text).reason_code == R.INCOMPLETE_UTTERANCE


def test_turn_detector_can_mark_utterance_incomplete(sku):
    result = resolve_quantity(sku("P006"), "5", utterance_complete=False)
    assert result.reason_code == R.INCOMPLETE_UTTERANCE
