from decimal import Decimal

import pytest

from app.catalogue.packs import (
    Dimension,
    PackParseError,
    find_spoken_pack,
    pack_matches,
    parse_pack_size,
)


@pytest.mark.parametrize(
    ("text", "base", "dimension"),
    [
        ("500 ml", 500, Dimension.VOLUME),
        ("1 litre", 1000, Dimension.VOLUME),
        ("5 litre", 5000, Dimension.VOLUME),
        ("500 g", 500, Dimension.MASS),
        ("1 kg", 1000, Dimension.MASS),
        ("40 g", 40, Dimension.MASS),
    ],
)
def test_catalogue_pack_sizes(text, base, dimension):
    pack = parse_pack_size(text)
    assert (pack.base_quantity, pack.dimension) == (Decimal(base), dimension)


def test_every_catalogue_pack_size_parses(catalogue):
    for product in catalogue:
        parse_pack_size(product.pack_size)  # raises on anything unrecognised


@pytest.mark.parametrize("text", ["large", "500", "ml 500", "2 boxes"])
def test_unrecognised_catalogue_pack_raises(text):
    with pytest.raises(PackParseError):
        parse_pack_size(text)


@pytest.mark.parametrize(
    ("utterance", "heard", "base"),
    [
        ("Parachute 500 ml ke 15", "500 ml", 500),
        ("Parachute 500ml", "500ml", 500),
        ("Saffola gold 1 ltr", "1 ltr", 1000),
        ("1.5 litre", "1.5 litre", 1500),
        ("oats 1 kg wala", "1 kg", 1000),
    ],
)
def test_spoken_pack_with_unit(utterance, heard, base):
    spoken = find_spoken_pack(utterance)
    assert spoken.text == heard
    assert spoken.pack.base_quantity == Decimal(base)


def test_spoken_wala_number_without_unit():
    spoken = find_spoken_pack("Parachute 500 wala")
    assert spoken.pack is None
    assert spoken.number == Decimal(500)


@pytest.mark.parametrize("utterance", ["Parachute ke 15 pieces", "das de do", "Parachute 10"])
def test_bare_numbers_are_quantities_not_packs(utterance):
    assert find_spoken_pack(utterance) is None


def test_pack_matching_respects_dimension_and_base_quantity():
    one_litre = parse_pack_size("1 litre")
    assert pack_matches(one_litre, find_spoken_pack("1000 ml"))
    assert not pack_matches(one_litre, find_spoken_pack("1 kg"))  # same number, wrong dimension
    assert pack_matches(one_litre, find_spoken_pack("1 wala"))
