"""Interpret a whole spoken order line ("Parachute 500 ml ke das") into SKU + quantity.

Combines product matching (catalogue) with quantity resolution. It never guesses: an
unclear product, pack or quantity comes back as a clarification reason.

Volume/mass orders across pack sizes (plan A-3), e.g. "10 litre Saffola Gold" where the
product comes in 1 L and 5 L:
1. Keep the pack sizes that divide the amount evenly.
2. If the retailer's history points to exactly one of those and it is not the unit-size
   pack (1 L / 1 kg), ask: they may mean their usual larger pack.
3. Otherwise prefer the unit-size pack (workbook README: "10 litres = 10 units" of
   1-litre Saffola Gold); else the only dividing pack; else ask.
"""

from decimal import Decimal

from app.catalogue.matching import match_products
from app.catalogue.schemas import ProductCandidate, ProductInfo
from app.units.parsing import UnitKind, parse_quantity_phrase
from app.units.resolver import clarify, is_measure_orderable, resolve_quantity
from app.units.schemas import ClarificationReason, QuantityResolution

UNIT_SIZE_BASE = Decimal(1000)  # 1 litre in ml, 1 kg in g


def _candidate(p: ProductInfo) -> ProductCandidate:
    return ProductCandidate(
        sku_id=p.sku_id,
        brand=p.brand,
        product_name=p.product_name,
        pack_size=p.pack_size,
        selling_unit=p.selling_unit,
    )


def _ambiguous(reason: ClarificationReason, products: list[ProductInfo], **detail):
    result = clarify(reason, None, **detail)
    return result.model_copy(update={"candidates": [_candidate(p) for p in products]})


def _pick_pack_for_measure(
    siblings: list[ProductInfo], measure_base: Decimal, last_orders: dict[str, int]
) -> ProductInfo | QuantityResolution:
    dividing = [p for p in siblings if measure_base % p.pack_base_quantity == 0]
    if not dividing:
        smallest = min(p.pack_base_quantity for p in siblings)
        reason = (
            ClarificationReason.PACK_NOT_AVAILABLE  # "500 ml" of 1 L / 5 L packs
            if measure_base < smallest
            else ClarificationReason.MEASURE_NOT_DIVISIBLE  # "7.5 litre"
        )
        return _ambiguous(reason, siblings)
    unit_size = [p for p in dividing if p.pack_base_quantity == UNIT_SIZE_BASE]
    bought = [p for p in dividing if p.sku_id in last_orders]
    if len(bought) == 1 and bought[0] not in unit_size:
        return _ambiguous(ClarificationReason.VOLUME_PACK_AMBIGUOUS, dividing)
    if unit_size:
        return unit_size[0]
    if len(dividing) == 1:
        return dividing[0]
    return _ambiguous(ClarificationReason.VOLUME_PACK_AMBIGUOUS, dividing)


def interpret_order_line(
    catalogue: list[ProductInfo],
    text: str,
    *,
    last_orders: dict[str, int] | None = None,
    utterance_complete: bool = True,
) -> QuantityResolution:
    last_orders = last_orders or {}
    phrase = parse_quantity_phrase(text)
    if not utterance_complete or phrase.incomplete:
        return clarify(ClarificationReason.INCOMPLETE_UTTERANCE, None, heard=text)

    search = match_products(catalogue, text)
    by_sku = {p.sku_id: p for p in catalogue}
    if search.total_matches == 0:
        return clarify(ClarificationReason.PRODUCT_NOT_FOUND, None, heard=text)

    matched = [by_sku[c.sku_id] for c in search.candidates]
    if search.total_matches == 1:
        product = matched[0]
    else:
        measures = [g for g in phrase.groups if g.unit_kind == UnitKind.MEASURE]
        same_product = len({p.product_name for p in matched}) == 1
        measure_sold = all(is_measure_orderable(p) for p in matched)
        if (
            search.total_matches == len(matched)
            and same_product
            and measure_sold
            and len(measures) == 1
            and search.requested_pack_available is False  # an amount, not a pack size
        ):
            picked = _pick_pack_for_measure(matched, measures[0].measure_base, last_orders)
            if isinstance(picked, QuantityResolution):
                return picked
            product = picked
        elif search.requested_pack_available is False:
            # "Parachute 2 litre": offer the sizes that do exist.
            return _ambiguous(
                ClarificationReason.PACK_NOT_AVAILABLE, matched, requested=search.requested_pack
            )
        else:
            return _ambiguous(ClarificationReason.SKU_AMBIGUOUS, matched, heard=text)

    return resolve_quantity(
        product,
        text,
        last_order_quantity=last_orders.get(product.sku_id),
        utterance_complete=utterance_complete,
    )
