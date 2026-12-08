"""Parse a spoken quantity phrase into numbers, units and intent flags (ADR-007).

Deterministic and data-driven (`numerals.json`); the language model is never trusted to do
the arithmetic. Examples:
    "das"                   -> one group: 10
    "do darjan box"         -> one group: 24, unit "box" (pack of units: needs clarifying)
    "dedh sau"              -> 150
    "Parachute 500 ml ke 15" -> two groups: 500 ml (measure) and 15
    "10 ya 15"              -> two groups + alternatives flag (ambiguous)
    "5 aur"                 -> 5 with the "more" flag (add to the existing line)
    "pichhli baar jitna"    -> no number, refers to last time
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from app.catalogue.packs import Dimension, measure_unit

NUMERALS_PATH = Path(__file__).with_name("numerals.json")

_DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_THOUSANDS_SEPARATOR = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_SPLIT = re.compile(r"[\s,;:!?/()\[\]\"'\-–—]+")
_PIECES = re.compile(r"\d+(?:\.\d+)?|[^\d.]+")
_TRAILING_CUT = re.compile(r"(\.\.\.|…|-|–|—)\s*$")
_FILLERS = frozenset({"ke", "ka", "ki", "of", "x", "wala", "wale", "wali"})


class UnitKind(StrEnum):
    BASE = "BASE"  # piece, packet, bottle, sachet: one selling unit each
    PACK_OF_UNITS = "PACK_OF_UNITS"  # box, carton, peti: count per pack unknown (ADR-007)
    MEASURE = "MEASURE"  # litre, ml, kg, g


@dataclass(frozen=True)
class Numerals:
    numbers: dict[str, Decimal]
    fractions: dict[str, Decimal]
    prefix_modifiers: dict[str, Decimal]
    multipliers: dict[str, Decimal]
    article_one: frozenset[str]
    verb_sensitive: frozenset[str]
    base_unit_words: frozenset[str]
    pack_of_units_words: frozenset[str]
    vague_words: frozenset[str]
    more_words: frozenset[str]
    less_words: frozenset[str]
    last_time_phrases: tuple[str, ...]
    alternative_words: frozenset[str]


@lru_cache
def load_numerals(path: Path = NUMERALS_PATH) -> Numerals:
    raw = json.loads(path.read_text(encoding="utf-8"))

    def dec(mapping: dict) -> dict[str, Decimal]:
        return {k.lower(): Decimal(str(v)) for k, v in mapping.items()}

    return Numerals(
        numbers=dec(raw["numbers"]),
        fractions=dec(raw["fractions"]),
        prefix_modifiers=dec(raw["prefix_modifiers"]),
        multipliers=dec(raw["multipliers"]),
        article_one=frozenset(raw["article_one"]),
        verb_sensitive=frozenset(raw.get("verb_sensitive_numbers", {})),
        base_unit_words=frozenset(raw["base_unit_words"]),
        pack_of_units_words=frozenset(raw["pack_of_units_words"]),
        vague_words=frozenset(raw["vague_words"]),
        more_words=frozenset(raw["more_words"]),
        less_words=frozenset(raw["less_words"]),
        last_time_phrases=tuple(" ".join(tokenize(p)) for p in raw["last_time_phrases"]),
        alternative_words=frozenset(raw["alternative_words"]),
    )


def tokenize(text: str) -> list[str]:
    """Lower-case tokens; digits split from letters ('10pcs'); decimals kept ('1.5')."""
    text = text.translate(_DEVANAGARI_DIGITS).lower().replace("…", " ")
    text = _THOUSANDS_SEPARATOR.sub("", text)
    tokens: list[str] = []
    for chunk in _SPLIT.split(text):
        for piece in _PIECES.findall(chunk):
            piece = piece.strip(".")
            if piece:
                tokens.append(piece)
    return tokens


@dataclass(frozen=True)
class NumberGroup:
    value: Decimal
    unit_word: str | None = None
    unit_kind: UnitKind | None = None
    measure_dimension: Dimension | None = None
    measure_base: Decimal | None = None  # value in ml or g, for MEASURE units
    more: bool = False  # "5 aur", "5 more"
    less: bool = False  # "5 kam"


@dataclass(frozen=True)
class QuantityPhrase:
    text: str
    groups: tuple[NumberGroup, ...]
    vague: bool
    refers_to_last_time: bool
    more: bool
    less: bool
    alternatives: bool  # "10 ya 15"
    incomplete: bool  # trailing "..." or a cut-off dash


def _is_number_word(token: str, n: Numerals) -> bool:
    return token in n.numbers or token in n.fractions or bool(re.fullmatch(r"\d+(\.\d+)?", token))


def _number_value(token: str, n: Numerals) -> Decimal:
    if token in n.numbers:
        return n.numbers[token]
    if token in n.fractions:
        return n.fractions[token]
    return Decimal(token)


def unit_kind_of(word: str, n: Numerals) -> UnitKind | None:
    if word in n.base_unit_words:
        return UnitKind.BASE
    if word in n.pack_of_units_words:
        return UnitKind.PACK_OF_UNITS
    if measure_unit(word):
        return UnitKind.MEASURE
    return None


def _starts_number(tokens: list[str], i: int, n: Numerals) -> bool:
    token = tokens[i]
    nxt = tokens[i + 1] if i + 1 < len(tokens) else None
    if token in n.verb_sensitive:
        # "do" is 2 only before a multiplier, a unit or another number ("do darjan",
        # "do piece", "do teen" = 2-3); otherwise it is the verb in "de do", "bhej do".
        return nxt is not None and (
            nxt in n.multipliers or unit_kind_of(nxt, n) is not None or _is_number_word(nxt, n)
        )
    if _is_number_word(token, n):
        return True
    if (
        token in n.prefix_modifiers
        and nxt is not None
        and (_is_number_word(nxt, n) or nxt in n.multipliers)
    ):
        return True  # "sade teen", "sawa sau"
    if token in n.article_one and nxt in n.multipliers:
        return True
    return token in n.multipliers  # "darjan bhejo" -> 12


def _read_number(tokens: list[str], i: int, n: Numerals) -> tuple[Decimal, int]:
    """Read one number starting at i. Returns (value, index after it)."""
    total = Decimal(0)
    current: Decimal | None = None
    last_was_multiplier = False
    last_was_digits = False
    modifier = Decimal(0)
    while i < len(tokens):
        token = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if token in n.prefix_modifiers and nxt is not None and _is_number_word(nxt, n):
            if current is not None and not last_was_multiplier:
                break
            modifier = n.prefix_modifiers[token]
            i += 1
            continue
        if token in n.prefix_modifiers and nxt in n.multipliers and current is None:
            current = Decimal(1) + n.prefix_modifiers[token]  # "sawa sau" -> 1.25 x 100
            i += 1
            continue
        if token in n.article_one and nxt in n.multipliers and current is None:
            current = Decimal(1)
            i += 1
            continue
        is_number = _is_number_word(token, n) and not (
            token in n.verb_sensitive and not _starts_number(tokens, i, n)
        )
        if is_number:
            value = _number_value(token, n) + modifier
            modifier = Decimal(0)
            if current is None:
                current = value
            elif last_was_multiplier and value < current:
                current += value  # "do sau pachas" -> 250
            elif (
                not last_was_digits
                and not token.isdigit()
                and current % 10 == 0
                and 20 <= current < 100
                and value < 10
            ):
                current += value  # "twenty five" -> 25 (words only; "20 5" stays two)
            else:
                break  # a separate number ("10 15", "do teen")
            last_was_multiplier = False
            last_was_digits = token[0].isdigit()
            i += 1
            continue
        if token in n.multipliers:
            multiplier = n.multipliers[token]
            if multiplier >= 1000:
                total += (current or Decimal(1)) * multiplier
                current = None
            else:
                current = (current or Decimal(1)) * multiplier
            last_was_multiplier = True
            i += 1
            continue
        break
    return total + (current or Decimal(0)), i


def parse_quantity_phrase(text: str, numerals: Numerals | None = None) -> QuantityPhrase:
    n = numerals or load_numerals()
    tokens = tokenize(text)
    joined = f" {' '.join(tokens)} "
    refers_to_last_time = any(f" {phrase} " in joined for phrase in n.last_time_phrases)

    groups: list[NumberGroup] = []
    alternatives = False
    i = 0
    while i < len(tokens):
        if not _starts_number(tokens, i, n):
            if tokens[i] in n.alternative_words and groups:
                alternatives = True
            i += 1
            continue
        start = i
        value, i = _read_number(tokens, i, n)
        if i == start:  # defensive: never loop forever
            i += 1
            continue

        unit_word = None
        j = i
        while j < len(tokens) and tokens[j] in _FILLERS and j - i < 1:
            j += 1
        if j < len(tokens) and unit_kind_of(tokens[j], n) is not None:
            unit_word = tokens[j]
            i = j + 1
        kind = unit_kind_of(unit_word, n) if unit_word else None
        dimension = base = None
        if kind == UnitKind.MEASURE:
            dimension, multiplier = measure_unit(unit_word)
            base = value * multiplier

        neighbours = {tokens[k] for k in (start - 1, i) if 0 <= k < len(tokens)}
        groups.append(
            NumberGroup(
                value=value,
                unit_word=unit_word,
                unit_kind=kind,
                measure_dimension=dimension,
                measure_base=base,
                more=bool(neighbours & n.more_words),
                less=bool(neighbours & n.less_words),
            )
        )

    token_set = set(tokens)
    return QuantityPhrase(
        text=text,
        groups=tuple(groups),
        vague=bool(token_set & n.vague_words),
        refers_to_last_time=refers_to_last_time,
        more=any(g.more for g in groups) or bool(refers_to_last_time and token_set & n.more_words),
        less=any(g.less for g in groups) or bool(refers_to_last_time and token_set & n.less_words),
        alternatives=alternatives and len(groups) > 1,
        incomplete=bool(_TRAILING_CUT.search(text.strip())),
    )
