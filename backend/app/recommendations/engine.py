"""Deterministic recommendation rules (ADR-006). Pure functions: no database, no clock.

1. Replenishment: a product the retailer buys is due when days since the last order reach
   `due_ratio_threshold` x its expected cycle. Cycle = 30 x last order / average monthly
   quantity. Ranked by how overdue it is, then preferred brand, then volume.
2. Suggested quantity = max(MOQ, average monthly x purchase frequency / 30), capped at stock.
   It is a prompt for discussion, never an order (ADR-006).
3. Out of stock: a due product is replaced by an in-stock substitute, if one exists (CS03).
4. Cross-sell and upsell come from the retailer's workbook opportunity first, then from
   basket rules. At most one per call (A-7). None when the workbook says "No clear opportunity".
5. A future-dated order is treated as "just bought": never due (M3 mock-data finding).
"""

from dataclasses import dataclass
from decimal import Decimal

from app.catalogue.schemas import ProductInfo
from app.inventory.schemas import Availability, StockCheck
from app.recommendations.cross_sell import CrossSellMap, OpportunityType
from app.recommendations.schemas import (
    Recommendation,
    RecommendationConfig,
    RecommendationKind,
    RecommendationSet,
)
from app.retailers.schemas import PurchaseSummary, RetailerContext


@dataclass(frozen=True)
class EngineInput:
    context: RetailerContext
    products: dict[str, ProductInfo]  # whole catalogue
    stock: dict[str, StockCheck]  # the mapped distributor's stock
    cmap: CrossSellMap
    config: RecommendationConfig
    limit: int
    include_cross_sell: bool = True
    cross_sell_cooldown: bool = False  # the retailer was upset by a suggestion (FR-19)
    draft_skus: frozenset[str] = frozenset()  # already in the order being built


def orderable_units(sku_id: str, product: ProductInfo | None, stock: dict[str, StockCheck]) -> int:
    """Units that can be offered: the stock, if it covers at least one MOQ, else zero."""
    check = stock.get(sku_id)
    if product is None or check is None or check.availability == Availability.NOT_STOCKED:
        return 0
    return check.available_units if check.available_units >= product.moq_units else 0


def _suggested_quantity(
    history: PurchaseSummary,
    product: ProductInfo,
    frequency_days: int,
    config: RecommendationConfig,
    available: int,
) -> int:
    expected = Decimal(history.average_monthly_quantity_units) * frequency_days
    expected = Decimal(round(expected / config.days_per_month))
    return min(available, max(product.moq_units, int(expected)))


def _cycle_days(history: PurchaseSummary, config: RecommendationConfig) -> Decimal:
    return (
        Decimal(config.days_per_month)
        * history.last_order_quantity_units
        / max(history.average_monthly_quantity_units, 1)
    )


def overdue_ratio(history: PurchaseSummary, config: RecommendationConfig) -> Decimal | None:
    """Days since the last order divided by the expected cycle; None if it cannot be judged."""
    if history.last_order_quantity_units <= 0 or history.days_since_last_order < 0:
        return None
    return Decimal(history.days_since_last_order) / _cycle_days(history, config)


def _due(history: PurchaseSummary, config: RecommendationConfig) -> tuple[Decimal, Decimal] | None:
    """(cycle days, due ratio) if the product is due, else None."""
    ratio = overdue_ratio(history, config)
    if ratio is None or ratio < config.due_ratio_threshold:
        return None
    return _cycle_days(history, config), ratio


def _replenishment(inp: EngineInput) -> list[Recommendation]:
    ctx, config = inp.context, inp.config
    preferred = set(ctx.preferences.preferred_brands)
    due: list[tuple[PurchaseSummary, ProductInfo, Decimal, Decimal]] = []
    for history in ctx.purchase_history:
        product = inp.products.get(history.sku_id)
        verdict = _due(history, config)
        if history.sku_id in inp.draft_skus:  # already being ordered
            continue
        if product is not None and verdict is not None:
            due.append((history, product, verdict[0], verdict[1]))
    due.sort(
        key=lambda d: (
            -d[3],  # most overdue first
            d[1].brand not in preferred,
            -d[0].average_monthly_quantity_units,
            d[0].sku_id,
        )
    )

    items: list[Recommendation] = []
    for history, product, cycle, _ratio in due:
        available = orderable_units(history.sku_id, product, inp.stock)
        if available > 0:
            items.append(
                Recommendation(
                    sku_id=product.sku_id,
                    product_name=product.product_name,
                    kind=RecommendationKind.REPLENISHMENT,
                    reason_code="HISTORICAL_REPLENISHMENT",
                    reason=(
                        f"You last ordered {product.product_name} "
                        f"{history.days_since_last_order} days ago and usually reorder about "
                        f"every {int(cycle.to_integral_value())} days."
                    ),
                    suggested_quantity=_suggested_quantity(
                        history, product, ctx.preferences.purchase_frequency_days, config, available
                    ),
                    available_stock_units=available,
                )
            )
            continue
        # Out of stock: offer the first in-stock substitute that is not already in the order.
        for sub_sku in inp.cmap.substitutes_for(product.sku_id):
            sub = inp.products.get(sub_sku)
            sub_units = orderable_units(sub_sku, sub, inp.stock)
            if sub is not None and sub_units > 0 and sub_sku not in inp.draft_skus:
                items.append(
                    Recommendation(
                        sku_id=sub.sku_id,
                        product_name=sub.product_name,
                        kind=RecommendationKind.SUBSTITUTE,
                        reason_code="OUT_OF_STOCK_SUBSTITUTE",
                        reason=(
                            f"{product.product_name} is not available right now. "
                            f"{sub.product_name} ({sub.pack_size}) is a similar option."
                        ),
                        suggested_quantity=None,
                        available_stock_units=sub_units,
                        replaces_sku_id=product.sku_id,
                    )
                )
                break
    return items


def _cross_sell(inp: EngineInput, excluded: set[str]) -> list[Recommendation]:
    ctx, cmap = inp.context, inp.cmap
    opportunity = cmap.opportunities.get(ctx.preferences.cross_sell_opportunity)
    if opportunity is None or opportunity.type == OpportunityType.NONE:
        return []
    bought = {h.sku_id for h in ctx.purchase_history}
    triggers = bought | inp.draft_skus
    candidates: list[Recommendation] = []

    def add(sku_id: str, kind: RecommendationKind, code: str, reason: str, rule_id: str | None):
        product = inp.products.get(sku_id)
        units = orderable_units(sku_id, product, inp.stock)
        if product is None or units == 0 or sku_id in excluded or sku_id in inp.draft_skus:
            return
        if any(c.sku_id == sku_id for c in candidates):
            return
        candidates.append(
            Recommendation(
                sku_id=sku_id,
                product_name=product.product_name,
                kind=kind,
                reason_code=code,
                reason=reason,
                suggested_quantity=None,
                available_stock_units=units,
                rule_id=rule_id,
            )
        )

    for sku_id in opportunity.sku_ids:
        if opportunity.type == OpportunityType.REPLENISHMENT or sku_id not in bought:
            add(
                sku_id,
                RecommendationKind.CROSS_SELL,
                "WORKBOOK_OPPORTUNITY",
                ctx.preferences.cross_sell_opportunity,
                None,
            )

    segment = ctx.retailer.segment
    for rule in cmap.basket_rules:
        if not rule.applies_to_segment(segment) or not set(rule.trigger_sku_ids) & triggers:
            continue
        kind = RecommendationKind(rule.type)
        code = "BASKET_UPSELL" if kind == RecommendationKind.UPSELL else "BASKET_CROSS_SELL"
        for sku_id in rule.sku_ids:
            if sku_id not in bought:
                add(sku_id, kind, code, rule.reason, rule.id)
    return candidates


def recommend(inp: EngineInput) -> RecommendationSet:
    ctx = inp.context
    replenishment = _replenishment(inp)
    suppressed: str | None = None
    cross: list[Recommendation] = []
    if not inp.include_cross_sell:
        suppressed = "DISABLED"
    elif ctx.preferences.cross_sell_opportunity == "No clear opportunity":
        suppressed = "NO_CLEAR_OPPORTUNITY"
    elif inp.cross_sell_cooldown:
        suppressed = "COOLDOWN"
    else:
        excluded = {r.sku_id for r in replenishment}
        cross = _cross_sell(inp, excluded)[: inp.config.max_cross_sell_per_call]

    # A cross-sell takes one slot only when there is room for a replenishment item as well,
    # so a small limit never drops the retailer's own replenishment in favour of a cross-sell.
    cross_slots = min(len(cross), inp.config.max_cross_sell_per_call, inp.limit - 1)
    cross = cross[: max(cross_slots, 0)]
    items = replenishment[: inp.limit - len(cross)] + cross
    return RecommendationSet(
        retailer_id=ctx.retailer.retailer_id,
        distributor_id=ctx.distributor_id,
        as_of=ctx.as_of,
        items=items,
        cross_sell_suppressed=suppressed,
    )
