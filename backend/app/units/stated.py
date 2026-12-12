"""Did the retailer themselves say how many pieces are in a box? (ADR-007 amendment)

The agent model passes `retailer_stated_units_per_pack` to the quantity tool, and the backend
multiplies by it. A model that is unsure can guess a number (a live call turned "10 box" into
10 pieces by passing 1), so the number is only accepted when it is in the retailer's own words.
Pure: no database.
"""

from app.units.parsing import UnitKind, parse_quantity_phrase


def retailer_said_pack_content(utterance: str | None, units_per_pack: int) -> bool:
    """True if `units_per_pack` is one of the numbers the retailer said, other than a box
    count ("10 box") or a pack size ("200 ml"): "24 ka hota hai", "ek box mein 12 piece",
    "ek darjan per box"."""
    if not utterance:
        return False
    stated = {
        group.value
        for group in parse_quantity_phrase(utterance).groups
        if group.unit_kind not in (UnitKind.PACK_OF_UNITS, UnitKind.MEASURE)
    }
    return units_per_pack in stated
