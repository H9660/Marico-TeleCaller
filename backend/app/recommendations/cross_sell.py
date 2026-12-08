"""Cross-sell, upsell and substitute rules (ADR-006: deterministic, explainable).

Three sections in `cross_sell_map.json`:
- `opportunities`: the workbook's per-retailer `Cross_Sell_Opportunity` values -> SKUs.
  Keys must match the sheet exactly; retailer-specific, so it takes priority.
- `basket_rules`: catalogue-wide "buys X -> suggest Y" rules (cross-sell and pack
  trade-ups), triggered by purchase history or the current order. Each has a `reason`
  the agent can say in simple words (FR-07).
- `substitutes`: interchangeable SKUs, used only to offer an alternative when the
  requested SKU is out of stock (CS03); never as cross-sell.

This module only defines and validates the rules. Applying them (stock filter, one
suggestion per call, skip SKUs already bought or ordered) belongs to the recommendation
service.
"""

import json
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field, field_validator, model_validator

MAP_PATH = Path(__file__).with_name("cross_sell_map.json")


class OpportunityType(StrEnum):
    NONE = "NONE"
    UPSELL = "UPSELL"
    CROSS_SELL = "CROSS_SELL"
    REPLENISHMENT = "REPLENISHMENT"


class CrossSellRule(BaseModel):
    """A workbook `Cross_Sell_Opportunity` value mapped to SKUs."""

    type: OpportunityType
    sku_ids: list[str]
    # For upsell/trade-up: the SKUs the suggestion replaces (e.g. 200 ml -> 500 ml).
    from_sku_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _consistent(self) -> "CrossSellRule":
        if (self.type == OpportunityType.NONE) != (not self.sku_ids):
            raise ValueError("NONE must have no SKUs, and any other type needs at least one")
        if self.type == OpportunityType.UPSELL and not self.from_sku_ids:
            raise ValueError("UPSELL needs from_sku_ids")
        return self


class BasketRule(BaseModel):
    """If the retailer buys (history) or orders (draft) a trigger SKU, suggest `sku_ids`."""

    id: str
    type: OpportunityType
    trigger_sku_ids: list[str] = Field(min_length=1)
    sku_ids: list[str] = Field(min_length=1)
    reason: str = Field(min_length=1)
    # Workbook `Retailer_Segment` values; empty means every segment.
    eligible_segments: list[str] = Field(default_factory=list)

    @field_validator("type")
    @classmethod
    def _basket_type(cls, value: OpportunityType) -> OpportunityType:
        if value not in (OpportunityType.CROSS_SELL, OpportunityType.UPSELL):
            raise ValueError("basket rules are CROSS_SELL or UPSELL")
        return value

    @model_validator(mode="after")
    def _no_self_suggestion(self) -> "BasketRule":
        if overlap := set(self.trigger_sku_ids) & set(self.sku_ids):
            raise ValueError(f"rule {self.id} suggests its own trigger SKUs {sorted(overlap)}")
        return self

    def applies_to_segment(self, segment: str) -> bool:
        return not self.eligible_segments or segment in self.eligible_segments


class SubstituteGroup(BaseModel):
    id: str
    sku_ids: list[str] = Field(min_length=2)
    reason: str = Field(min_length=1)


class CrossSellMap(BaseModel):
    version: int
    source: str
    status: str
    opportunities: dict[str, CrossSellRule]
    basket_rules: list[BasketRule] = Field(default_factory=list)
    substitutes: list[SubstituteGroup] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_ids(self) -> "CrossSellMap":
        ids = [r.id for r in self.basket_rules] + [g.id for g in self.substitutes]
        if duplicates := sorted({i for i in ids if ids.count(i) > 1}):
            raise ValueError(f"duplicate rule ids {duplicates}")
        return self

    def all_sku_ids(self) -> set[str]:
        skus = {s for r in self.opportunities.values() for s in [*r.sku_ids, *r.from_sku_ids]}
        skus |= {s for r in self.basket_rules for s in [*r.trigger_sku_ids, *r.sku_ids]}
        skus |= {s for g in self.substitutes for s in g.sku_ids}
        return skus

    def substitutes_for(self, sku_id: str) -> list[str]:
        """Other SKUs interchangeable with `sku_id`, in file order."""
        return [
            s for g in self.substitutes if sku_id in g.sku_ids for s in g.sku_ids if s != sku_id
        ]


@lru_cache
def load_cross_sell_map(path: Path = MAP_PATH) -> CrossSellMap:
    return CrossSellMap.model_validate(json.loads(path.read_text(encoding="utf-8")))
