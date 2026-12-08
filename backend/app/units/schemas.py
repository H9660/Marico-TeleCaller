"""Quantity/unit resolution results (api_design §9 `resolve-unit`, tool `resolve_quantity_unit`)."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.catalogue.schemas import ProductCandidate


class UnitResolution(StrEnum):
    EXPLICIT = "EXPLICIT"  # a count in the SKU's selling unit ("10", "10 piece")
    MEASURE_CONVERTED = "MEASURE_CONVERTED"  # "10 litre" of a 1-litre pack -> 10
    RETAILER_STATED = "RETAILER_STATED"  # "2 box, 24 per box" -> 48 (this call only)
    SAME_AS_LAST_TIME = "SAME_AS_LAST_TIME"  # "pichhli baar jitna"
    RELATIVE_TO_LAST_TIME = "RELATIVE_TO_LAST_TIME"  # "pichhli baar se 5 zyada"


class QuantityMode(StrEnum):
    SET = "SET"  # the line quantity becomes this (default, FR-11)
    ADD = "ADD"  # the retailer explicitly asked for more ("5 aur")


class ClarificationReason(StrEnum):
    INCOMPLETE_UTTERANCE = "INCOMPLETE_UTTERANCE"  # cut off / call dropped (NFR-17)
    PRODUCT_NOT_FOUND = "PRODUCT_NOT_FOUND"
    SKU_AMBIGUOUS = "SKU_AMBIGUOUS"  # several products match (CS12)
    VOLUME_PACK_AMBIGUOUS = "VOLUME_PACK_AMBIGUOUS"  # "10 litre": 1 L or 5 L packs?
    PACK_NOT_AVAILABLE = "PACK_NOT_AVAILABLE"  # product doesn't come in that size
    QUANTITY_MISSING = "QUANTITY_MISSING"
    QUANTITY_AMBIGUOUS = "QUANTITY_AMBIGUOUS"  # vague, a range, or alternatives (CS11)
    UNIT_MAPPING_NOT_FOUND = "UNIT_MAPPING_NOT_FOUND"  # box/carton with no mapping (CS07)
    UNIT_MISMATCH = "UNIT_MISMATCH"  # e.g. "2 kg" of an oil
    MEASURE_NOT_DIVISIBLE = "MEASURE_NOT_DIVISIBLE"  # "7 litre" of 5-litre packs
    QUANTITY_NOT_WHOLE = "QUANTITY_NOT_WHOLE"  # "dhai piece"
    INVALID_QUANTITY = "INVALID_QUANTITY"  # zero or negative
    BELOW_MOQ = "BELOW_MOQ"
    NO_PREVIOUS_ORDER = "NO_PREVIOUS_ORDER"  # "same as last time" without history


class QuantityResolution(BaseModel):
    """Either a resolved quantity in the SKU's selling unit, or a reason to ask.

    `requires_read_back` means the agent must repeat the converted quantity in selling
    units and get agreement before it goes into the draft (ADR-007).
    """

    model_config = ConfigDict(frozen=True)

    resolved: bool
    requires_clarification: bool
    sku_id: str | None = None
    canonical_quantity: int | None = None
    canonical_unit: str | None = None  # the SKU's Selling_Unit, verbatim
    unit_resolution: UnitResolution | None = None
    mode: QuantityMode = QuantityMode.SET
    requires_read_back: bool = False
    reason_code: ClarificationReason | None = None
    selling_unit: str | None = None  # so the agent can ask "kitne <selling unit>?"
    candidates: list[ProductCandidate] = Field(default_factory=list)
    detail: dict[str, Any] = Field(default_factory=dict)
