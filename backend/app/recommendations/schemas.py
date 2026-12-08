"""Recommendation DTOs (api_design §8, FR-07/FR-08, ADR-006)."""

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class RecommendationKind(StrEnum):
    REPLENISHMENT = "REPLENISHMENT"  # a product they regularly buy and may be due
    SUBSTITUTE = "SUBSTITUTE"  # offered instead of an out-of-stock replenishment (CS03)
    CROSS_SELL = "CROSS_SELL"
    UPSELL = "UPSELL"


class RecommendationConfig(BaseModel):
    """Calibration values (plan §8 M6). Config, not code, so they can change without edits."""

    model_config = ConfigDict(frozen=True)

    due_ratio_threshold: Decimal = Decimal("0.8")  # days since order / expected cycle
    days_per_month: int = 30
    max_cross_sell_per_call: int = 1  # plan A-7
    default_limit: int = 3


class Recommendation(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku_id: str
    product_name: str
    kind: RecommendationKind
    reason_code: str
    reason: str  # short, plain language the agent can say (FR-07)
    suggested_quantity: int | None = None  # a prompt for discussion, never an order (ADR-006)
    available_stock_units: int
    quantity_is_suggestion_only: Literal[True] = True
    replaces_sku_id: str | None = None
    rule_id: str | None = None


class RecommendationSet(BaseModel):
    model_config = ConfigDict(frozen=True)

    retailer_id: str
    distributor_id: str
    as_of: date
    items: list[Recommendation] = Field(default_factory=list)
    # Why cross-sell was not offered, if it was not: NO_CLEAR_OPPORTUNITY, COOLDOWN.
    cross_sell_suppressed: str | None = None
