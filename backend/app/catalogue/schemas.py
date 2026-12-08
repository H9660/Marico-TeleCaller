"""Catalogue data returned by the service (never ORM objects across module boundaries)."""

from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.catalogue.packs import Dimension


class ProductInfo(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku_id: str
    brand: str
    product_name: str
    pack_size: str  # verbatim, e.g. "500 ml"
    category: str
    mrp_inr: Decimal  # reference only
    distributor_billing_price_inr: Decimal  # used for order value
    selling_unit: str
    moq_units: int
    pack_base_quantity: Decimal  # ml or g
    pack_dimension: Dimension


class ProductCandidate(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku_id: str
    brand: str
    product_name: str
    pack_size: str
    selling_unit: str


class ProductSearchResult(BaseModel):
    """Outcome of matching spoken text to the catalogue (CS12: never silently pick one).

    - `candidates` empty: nothing matched.
    - one candidate: unambiguous.
    - several: `ambiguous` is True and the agent must ask which one.
    `requested_pack_available` is False when the retailer named a pack size that none of
    the matching products comes in (e.g. "Parachute 2 litre").
    """

    model_config = ConfigDict(frozen=True)

    query: str
    candidates: list[ProductCandidate]
    ambiguous: bool
    total_matches: int
    requested_pack: str | None = None
    requested_pack_available: bool | None = None
