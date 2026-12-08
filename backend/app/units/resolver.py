"""Resolve a spoken quantity for one SKU into its selling unit (ADR-007, FR-09).

Rules (all deterministic):
- Plain counts and base units ("10", "10 piece", "das packet") are the SKU's selling unit.
- Box/carton/peti/case: the workbook has no conversion, so always ask, unless the
  retailer states the pack content; then the backend multiplies and asks for a read-back.
- Litres/kg: a size equal to the SKU's own pack just describes the pack. Any other
  amount is converted only for SKUs sold as measure packs ("1-litre pack") and only if it
  divides evenly into packs ("10 litre" of 1-litre packs -> 10).
- "Same as last time" uses the last order quantity; vague words, ranges and alternatives
  are never guessed (CS11).
- A cut-off utterance is never acted on (NFR-17).
"""

import re
from dataclasses import replace
from decimal import Decimal

from app.catalogue.packs import measure_unit, parse_pack_size
from app.catalogue.schemas import ProductInfo
from app.units.parsing import (
    NumberGroup,
    QuantityPhrase,
    UnitKind,
    load_numerals,
    parse_quantity_phrase,
    unit_kind_of,
)
from app.units.schemas import (
    ClarificationReason,
    QuantityMode,
    QuantityResolution,
    UnitResolution,
)

_MEASURE_SELLING_UNIT = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*-?\s*([a-z]+)\s+pack\s*$")


def is_measure_orderable(product: ProductInfo) -> bool:
    """True for SKUs sold as measure packs, e.g. Selling_Unit '1-litre pack'."""
    match = _MEASURE_SELLING_UNIT.match(product.selling_unit.lower())
    return bool(match and measure_unit(match.group(2)))


def clarify(
    reason: ClarificationReason, product: ProductInfo | None = None, **detail
) -> QuantityResolution:
    return QuantityResolution(
        resolved=False,
        requires_clarification=True,
        sku_id=product.sku_id if product else None,
        reason_code=reason,
        selling_unit=product.selling_unit if product else None,
        detail={k: v for k, v in detail.items() if v is not None},
    )


def _resolved(
    product: ProductInfo,
    quantity: Decimal,
    how: UnitResolution,
    mode: QuantityMode,
    **detail,
) -> QuantityResolution:
    if quantity != quantity.to_integral_value():
        return clarify(ClarificationReason.QUANTITY_NOT_WHOLE, product, heard=str(quantity))
    if quantity <= 0:
        return clarify(ClarificationReason.INVALID_QUANTITY, product, heard=str(quantity))
    if quantity < product.moq_units:
        return clarify(ClarificationReason.BELOW_MOQ, product, moq_units=product.moq_units)
    return QuantityResolution(
        resolved=True,
        requires_clarification=False,
        sku_id=product.sku_id,
        canonical_quantity=int(quantity),
        canonical_unit=product.selling_unit,
        unit_resolution=how,
        mode=mode,
        requires_read_back=how != UnitResolution.EXPLICIT,
        selling_unit=product.selling_unit,
        detail={k: v for k, v in detail.items() if v is not None},
    )


def _is_pack_descriptor(group: NumberGroup, product: ProductInfo) -> bool:
    if group.unit_kind != UnitKind.MEASURE:
        return False
    pack = parse_pack_size(product.pack_size)
    return group.measure_dimension == pack.dimension and group.measure_base == pack.base_quantity


def _with_unit(group: NumberGroup, spoken_unit: str) -> NumberGroup:
    """The same number with an explicitly supplied unit word."""
    unit = spoken_unit.strip().lower()
    kind = unit_kind_of(unit, load_numerals())
    dimension = base = None
    if kind == UnitKind.MEASURE:
        dimension, multiplier = measure_unit(unit)
        base = group.value * multiplier
    return replace(
        group, unit_word=unit, unit_kind=kind, measure_dimension=dimension, measure_base=base
    )


def _phrase_from_number(quantity: Decimal | int | float, spoken_unit: str | None) -> QuantityPhrase:
    """Build a phrase from a numeric quantity + unit word (api_design request form)."""
    group = NumberGroup(Decimal(str(quantity)))
    if spoken_unit:
        group = _with_unit(group, spoken_unit)
    return QuantityPhrase(
        text=f"{quantity} {spoken_unit or ''}".strip(),
        groups=(group,),
        vague=False,
        refers_to_last_time=False,
        more=False,
        less=False,
        alternatives=False,
        incomplete=False,
    )


def resolve_quantity(
    product: ProductInfo,
    quantity_text: str | None = None,
    *,
    quantity: Decimal | int | float | None = None,
    spoken_unit: str | None = None,
    retailer_stated_units_per_pack: int | None = None,
    last_order_quantity: int | None = None,
    utterance_complete: bool = True,
) -> QuantityResolution:
    if quantity_text is None and quantity is None:
        return clarify(ClarificationReason.QUANTITY_MISSING, product)
    if quantity is not None and quantity_text is None:
        phrase = _phrase_from_number(quantity, spoken_unit)
    else:
        # A separately supplied unit is read as part of the phrase ("do" + "box" -> "do box"),
        # so it attaches to its number exactly as if spoken together.
        text = quantity_text
        if spoken_unit and spoken_unit.strip().lower() not in quantity_text.lower():
            text = f"{quantity_text} {spoken_unit}"
        phrase = parse_quantity_phrase(text)

    if not utterance_complete or phrase.incomplete:
        return clarify(ClarificationReason.INCOMPLETE_UTTERANCE, product, heard=phrase.text)
    mode = QuantityMode.ADD if phrase.more and not phrase.refers_to_last_time else QuantityMode.SET
    measure_sold = is_measure_orderable(product)

    # A size equal to the SKU's own pack only describes the pack ("Parachute 500 ml ke 15",
    # "Saffola Gold 1 litre"): it is never read as an amount, so the count is asked for.
    groups = [g for g in phrase.groups if not _is_pack_descriptor(g, product)]

    if phrase.refers_to_last_time:
        if phrase.vague or len(groups) > 1:
            return clarify(ClarificationReason.QUANTITY_AMBIGUOUS, product, heard=phrase.text)
        if last_order_quantity is None:
            return clarify(ClarificationReason.NO_PREVIOUS_ORDER, product)
        if not groups:
            if phrase.more or phrase.less:  # "a bit more than last time"
                return clarify(ClarificationReason.QUANTITY_AMBIGUOUS, product, heard=phrase.text)
            return _resolved(
                product,
                Decimal(last_order_quantity),
                UnitResolution.SAME_AS_LAST_TIME,
                QuantityMode.SET,
                last_order_quantity=last_order_quantity,
            )
        delta = groups[0].value
        if not (phrase.more or phrase.less):
            return clarify(ClarificationReason.QUANTITY_AMBIGUOUS, product, heard=phrase.text)
        total = Decimal(last_order_quantity) + (delta if phrase.more else -delta)
        return _resolved(
            product,
            total,
            UnitResolution.RELATIVE_TO_LAST_TIME,
            QuantityMode.SET,
            last_order_quantity=last_order_quantity,
        )

    if phrase.vague or phrase.alternatives or len(groups) > 1:
        return clarify(ClarificationReason.QUANTITY_AMBIGUOUS, product, heard=phrase.text)
    if not groups:
        return clarify(ClarificationReason.QUANTITY_MISSING, product)

    group = groups[0]
    if group.unit_kind == UnitKind.PACK_OF_UNITS:
        if retailer_stated_units_per_pack is None:
            return clarify(
                ClarificationReason.UNIT_MAPPING_NOT_FOUND,
                product,
                spoken_unit=group.unit_word,
                spoken_quantity=str(group.value),
            )
        per_pack = Decimal(str(retailer_stated_units_per_pack))
        if per_pack <= 0 or per_pack != per_pack.to_integral_value():
            return clarify(
                ClarificationReason.INVALID_QUANTITY, product, units_per_pack=str(per_pack)
            )
        return _resolved(
            product,
            group.value * per_pack,
            UnitResolution.RETAILER_STATED,
            mode,
            spoken_unit=group.unit_word,
            spoken_quantity=str(group.value),
            units_per_pack=int(per_pack),
        )

    if group.unit_kind == UnitKind.MEASURE:
        pack = parse_pack_size(product.pack_size)
        if group.measure_dimension != pack.dimension:
            return clarify(ClarificationReason.UNIT_MISMATCH, product, spoken_unit=group.unit_word)
        if not measure_sold:
            # e.g. "Parachute 2 litre": that pack size does not exist for this SKU.
            return clarify(
                ClarificationReason.PACK_NOT_AVAILABLE,
                product,
                requested=f"{group.value} {group.unit_word}",
                pack_size=product.pack_size,
            )
        packs, remainder = divmod(group.measure_base, pack.base_quantity)
        if remainder:
            return clarify(
                ClarificationReason.MEASURE_NOT_DIVISIBLE,
                product,
                requested=f"{group.value} {group.unit_word}",
                pack_size=product.pack_size,
            )
        return _resolved(
            product,
            packs,
            UnitResolution.MEASURE_CONVERTED,
            mode,
            requested=f"{group.value} {group.unit_word}",
            pack_size=product.pack_size,
        )

    return _resolved(product, group.value, UnitResolution.EXPLICIT, mode)
