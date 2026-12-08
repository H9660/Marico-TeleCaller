"""Spoken quantity parsing: numbers, units and intent flags (ADR-007)."""

from decimal import Decimal

import pytest

from app.units.parsing import UnitKind, load_numerals, parse_quantity_phrase, tokenize


def _values(text):
    return [g.value for g in parse_quantity_phrase(text).groups]


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("das", 10),
        ("dus", 10),
        ("15", 15),
        ("pandrah", 15),
        ("pachchis", 25),
        ("bees", 20),
        ("chalis", 40),
        ("ninyanve", 99),
        ("teen sau", 300),
        ("dedh sau", 150),
        ("dhai sau", 250),
        ("sade teen sau", 350),
        ("sawa sau", 125),
        ("paune do sau", 175),
        ("paune sau", 75),
        ("sawa darjan", 15),
        ("do sau pachas", 250),
        ("ek hazaar", 1000),
        ("do hazaar paanch sau", 2500),
        ("do darjan", 24),
        ("darjan", 12),
        ("a dozen", 12),
        ("twenty five", 25),
        ("one hundred", 100),
        ("दस", 10),
        ("पंद्रह", 15),
        ("डेढ़ सौ", 150),
        ("१०", 10),
        ("1,000", 1000),
        ("1.5", Decimal("1.5")),
        ("dhai", Decimal("2.5")),
        ("aadha", Decimal("0.5")),
    ],
)
def test_single_numbers(text, value):
    assert _values(text) == [Decimal(value)]


@pytest.mark.parametrize("text", ["10 de do", "das bhej do", "15 kar do"])
def test_do_as_a_verb_is_not_two(text):
    assert len(parse_quantity_phrase(text).groups) == 1


@pytest.mark.parametrize(("text", "value"), [("do piece", 2), ("do darjan", 24), ("do box", 2)])
def test_do_before_unit_or_multiplier_is_two(text, value):
    assert _values(text) == [Decimal(value)]


def test_no_number_words():
    assert _values("bhej do") == []
    assert _values("haan ji theek hai") == []


@pytest.mark.parametrize(
    ("text", "values"),
    [
        ("10 ya 15", [10, 15]),
        ("do teen", [2, 3]),  # "2-3": a range, never summed
        ("2-3", [2, 3]),
        ("20 5", [20, 5]),  # digits are never combined like "twenty five"
    ],
)
def test_separate_numbers_stay_separate(text, values):
    assert _values(text) == [Decimal(v) for v in values]


def test_alternatives_flag():
    assert parse_quantity_phrase("10 ya 15").alternatives
    assert not parse_quantity_phrase("10 aur 15").alternatives


@pytest.mark.parametrize(
    ("text", "unit", "kind"),
    [
        ("10 piece", "piece", UnitKind.BASE),
        ("10pcs", "pcs", UnitKind.BASE),
        ("१० पीस", "पीस", UnitKind.BASE),
        ("das packet", "packet", UnitKind.BASE),
        ("2 boxes", "boxes", UnitKind.PACK_OF_UNITS),
        ("ek peti", "peti", UnitKind.PACK_OF_UNITS),
        ("3 carton", "carton", UnitKind.PACK_OF_UNITS),
        ("do patti", "patti", UnitKind.PACK_OF_UNITS),
        ("10 litre", "litre", UnitKind.MEASURE),
        ("5 kg", "kg", UnitKind.MEASURE),
        ("10 ke box", "box", UnitKind.PACK_OF_UNITS),  # one filler word allowed
    ],
)
def test_units_attach_to_their_number(text, unit, kind):
    (group,) = parse_quantity_phrase(text).groups
    assert (group.unit_word, group.unit_kind) == (unit, kind)


def test_measure_is_converted_to_base_units():
    (group,) = parse_quantity_phrase("1.5 litre").groups
    assert group.measure_base == Decimal("1500")


@pytest.mark.parametrize(
    ("text", "flag"),
    [
        ("5 aur", "more"),
        ("aur 5 piece", "more"),
        ("5 more", "more"),
        ("pichhli baar se 5 zyada", "more"),
        ("pichhli baar se 2 kam", "less"),
    ],
)
def test_more_and_less(text, flag):
    assert getattr(parse_quantity_phrase(text), flag)


@pytest.mark.parametrize(
    "text", ["same as last time", "pichhli baar jitna", "पिछली बार जितना", "last time wala"]
)
def test_last_time_references(text):
    assert parse_quantity_phrase(text).refers_to_last_time


@pytest.mark.parametrize("text", ["thoda zyada", "kuch bhej do", "send a few more", "about 10"])
def test_vague(text):
    assert parse_quantity_phrase(text).vague


@pytest.mark.parametrize("text", ["Saffola 5...", "Saffola 5…", "Parachute das -"])
def test_cut_off_utterances(text):
    assert parse_quantity_phrase(text).incomplete


def test_tokenizer_keeps_decimals_and_splits_glued_units():
    assert tokenize("1.5ltr aur 10pcs, 1,000") == ["1.5", "ltr", "aur", "10", "pcs", "1000"]


def test_colliding_everyday_words_are_not_numbers():
    numbers = load_numerals().numbers
    for word in ("bara", "tera", "chah", "so", "no"):
        assert word not in numbers
