"""Pack sizes: catalogue strings ("500 ml", "1 litre", "1 kg") and spoken pack mentions.

Everything is normalised to a base unit: millilitres for volume, grams for mass, so
"1 litre" == "1000 ml". Shared by product matching and (M4) unit resolution.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum


class Dimension(StrEnum):
    VOLUME = "volume"  # base unit: ml
    MASS = "mass"  # base unit: g


@dataclass(frozen=True)
class PackSize:
    number: Decimal  # as written, e.g. 1 for "1 litre"
    base_quantity: Decimal  # in ml or g, e.g. 1000 for "1 litre"
    dimension: Dimension


# Unit spellings in catalogue data and in speech -> (dimension, multiplier to base unit).
_UNITS: dict[str, tuple[Dimension, int]] = {
    "ml": (Dimension.VOLUME, 1),
    "l": (Dimension.VOLUME, 1000),
    "lt": (Dimension.VOLUME, 1000),
    "ltr": (Dimension.VOLUME, 1000),
    "litre": (Dimension.VOLUME, 1000),
    "litres": (Dimension.VOLUME, 1000),
    "liter": (Dimension.VOLUME, 1000),
    "liters": (Dimension.VOLUME, 1000),
    "g": (Dimension.MASS, 1),
    "gm": (Dimension.MASS, 1),
    "gms": (Dimension.MASS, 1),
    "gram": (Dimension.MASS, 1),
    "grams": (Dimension.MASS, 1),
    "kg": (Dimension.MASS, 1000),
    "kgs": (Dimension.MASS, 1000),
    "kilo": (Dimension.MASS, 1000),
}
_UNIT_PATTERN = "|".join(sorted(_UNITS, key=len, reverse=True))
_CATALOGUE_PACK = re.compile(rf"^\s*(\d+(?:\.\d+)?)\s*({_UNIT_PATTERN})\s*$", re.IGNORECASE)
# "500 ml", "500ml", "1.5 litre" inside free text.
_SPOKEN_PACK = re.compile(rf"(?<![\w.])(\d+(?:\.\d+)?)\s*({_UNIT_PATTERN})(?!\w)", re.IGNORECASE)
# "500 wala", "1 wali": a pack number without a unit.
_SPOKEN_WALA = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:wala|wali|wale|vala|vali|vale)(?!\w)")


class PackParseError(ValueError):
    pass


def measure_unit(word: str) -> tuple[Dimension, int] | None:
    """(dimension, multiplier to ml/g) for a measure word such as 'litre' or 'kg'."""
    return _UNITS.get(word.lower())


def _make(number: str, unit: str) -> PackSize:
    dimension, multiplier = _UNITS[unit.lower()]
    value = Decimal(number)
    return PackSize(number=value, base_quantity=value * multiplier, dimension=dimension)


def parse_pack_size(text: str) -> PackSize:
    """Parse a catalogue `Pack_Size` such as '500 ml' or '1 litre'."""
    match = _CATALOGUE_PACK.match(text)
    if not match:
        raise PackParseError(f"unrecognised pack size {text!r}")
    return _make(*match.groups())


@dataclass(frozen=True)
class SpokenPack:
    """A pack mention in an utterance. `pack` is None for a bare number ('500 wala')."""

    pack: PackSize | None
    number: Decimal
    text: str  # the words as heard, e.g. "500 ml" or "500 wala"


def find_spoken_pack(text: str) -> SpokenPack | None:
    """The first explicit pack mention in free text, if any.

    Bare numbers are ignored: in "Parachute 500 ml ke 15" the 15 is a quantity, not a
    pack. A number counts as a pack only with a unit or with "wala/wali".
    """
    if match := _SPOKEN_PACK.search(text):
        pack = _make(*match.groups())
        return SpokenPack(pack=pack, number=pack.number, text=match.group(0))
    if match := _SPOKEN_WALA.search(text.lower()):
        return SpokenPack(pack=None, number=Decimal(match.group(1)), text=match.group(0))
    return None


def pack_matches(product_pack: PackSize, spoken: SpokenPack) -> bool:
    if spoken.pack is not None:
        return (
            product_pack.dimension == spoken.pack.dimension
            and product_pack.base_quantity == spoken.pack.base_quantity
        )
    return product_pack.number == spoken.number
