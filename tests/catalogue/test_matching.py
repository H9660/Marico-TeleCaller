"""Spoken product reference -> catalogue candidates (FR-06, FR-09, CS12)."""

import pytest

from app.catalogue.matching import MAX_CANDIDATES, load_lexicon, match_products, normalise


def _skus(catalogue, text):
    return [c.sku_id for c in match_products(catalogue, text).candidates]


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        # Unambiguous references
        ("Parachute 500 ml", ["P001"]),
        ("Parachute coconut oil 1 litre", ["P003"]),
        ("Parachute nariyal tel chhoti", ["P002"]),
        ("Saffola Gold 5 litre", ["P007"]),
        ("badi Saffola Gold", ["P007"]),
        ("masala oats", ["P011"]),
        ("Livon serum chhota", ["P013"]),
        ("set wet deo", ["P015"]),
        ("setwet gel", ["P014"]),
        ("jasmine wala", ["P004"]),
        ("hair cream", ["P016"]),
        ("shahad", ["P019"]),
        ("peanut butter", ["P020"]),
        ("Parachute 500 wala", ["P001"]),
        # Devanagari, as Hindi speech-to-text may produce it
        ("पैराशूट 500 ml", ["P001"]),
        # Quantities in the same sentence are not pack sizes
        ("Parachute 500 ml ke 15 pieces", ["P001"]),
        ("Saffola Gold 1 litre ke 10", ["P006"]),
    ],
)
def test_unambiguous_references(catalogue, utterance, expected):
    result = match_products(catalogue, utterance)
    assert [c.sku_id for c in result.candidates] == expected
    assert result.ambiguous is False


@pytest.mark.parametrize(
    ("utterance", "expected"),
    [
        # CS12: "Parachute small bottle" must not be resolved silently.
        ("Parachute small bottle", ["P002", "P004", "P005"]),
        ("Saffola oil", ["P006", "P007", "P008"]),  # Gold vs Active, 1 L vs 5 L
        ("सफोला गोल्ड", ["P006", "P007"]),  # which pack?
        ("oats", ["P009", "P010", "P011"]),
        ("coconut oil 200 ml", ["P002", "P017"]),  # Parachute or Nihar?
        ("Nihar", ["P017", "P018"]),
        ("500 ml wala", ["P001", "P018"]),
    ],
)
def test_ambiguous_references_return_all_candidates(catalogue, utterance, expected):
    result = match_products(catalogue, utterance)
    assert [c.sku_id for c in result.candidates] == expected
    assert result.ambiguous is True


def test_requested_pack_that_does_not_exist_is_flagged(catalogue):
    result = match_products(catalogue, "Saffola Gold 500 ml")
    assert result.requested_pack == "500 ml"
    assert result.requested_pack_available is False
    # The real packs are offered instead, so the agent can say what exists.
    assert [c.sku_id for c in result.candidates] == ["P006", "P007"]


def test_requested_pack_that_exists_is_confirmed(catalogue):
    result = match_products(catalogue, "Parachute 500 ml")
    assert (result.requested_pack, result.requested_pack_available) == ("500 ml", True)


@pytest.mark.parametrize("utterance", ["kuch bhi", "Livon sachet", "", "haan ji"])
def test_no_match(catalogue, utterance):
    result = match_products(catalogue, utterance)
    assert result.candidates == []
    assert result.total_matches == 0
    assert result.ambiguous is False


def test_candidate_list_is_capped_for_speech(catalogue):
    result = match_products(catalogue, "Parachute 2 litre")
    assert result.total_matches == 6
    assert len(result.candidates) == MAX_CANDIDATES
    assert result.requested_pack_available is False


def test_brand_named_always_restricts_candidates(catalogue):
    for product in match_products(catalogue, "Nihar coconut oil").candidates:
        assert product.brand == "Nihar"


def test_normalise_maps_hinglish_and_devanagari_aliases():
    heard = normalise("Safola ka नारियल tel, set wet bhi", load_lexicon())
    assert heard.brands == {"Saffola", "Set Wet"}
    assert {"coconut", "oil"} <= heard.words


def test_result_is_deterministic(catalogue):
    first = match_products(catalogue, "Parachute small bottle")
    assert all(match_products(catalogue, "Parachute small bottle") == first for _ in range(5))
