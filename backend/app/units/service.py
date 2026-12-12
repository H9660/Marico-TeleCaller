"""Units service: backs the `resolve_quantity_unit` tool (api_design §9 `resolve-unit`).

The retailer comes from the call session (ADR-003). Nothing here writes data: a
retailer-stated pack content applies to this call only and is never stored (ADR-007).
"""

from decimal import Decimal

from sqlalchemy.orm import Session

from app.catalogue.service import get_product, list_products
from app.retailers.service import get_last_order_quantities
from app.units.interpret import interpret_order_line
from app.units.resolver import resolve_quantity
from app.units.schemas import QuantityResolution
from app.units.stated import retailer_said_pack_content

__all__ = ["interpret_line_for_retailer", "resolve_quantity_unit", "retailer_said_pack_content"]


def resolve_quantity_unit(
    session: Session,
    retailer_id: str,
    sku_id: str,
    *,
    quantity_text: str | None = None,
    quantity: Decimal | int | float | None = None,
    spoken_unit: str | None = None,
    retailer_stated_units_per_pack: int | None = None,
    utterance_complete: bool = True,
) -> QuantityResolution:
    """Resolve a quantity for a known SKU. Raises UNKNOWN_SKU / RETAILER_NOT_FOUND."""
    product = get_product(session, sku_id)
    last_orders = get_last_order_quantities(session, retailer_id)
    return resolve_quantity(
        product,
        quantity_text,
        quantity=quantity,
        spoken_unit=spoken_unit,
        retailer_stated_units_per_pack=retailer_stated_units_per_pack,
        last_order_quantity=last_orders.get(sku_id),
        utterance_complete=utterance_complete,
    )


def interpret_line_for_retailer(
    session: Session, retailer_id: str, text: str, *, utterance_complete: bool = True
) -> QuantityResolution:
    """Interpret a whole order line ("Parachute 500 ml ke das") for this retailer."""
    return interpret_order_line(
        list_products(session),
        text,
        last_orders=get_last_order_quantities(session, retailer_id),
        utterance_complete=utterance_complete,
    )
