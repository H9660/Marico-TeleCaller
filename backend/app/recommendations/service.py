"""Recommendations service: loads the data for the pure engine and enforces call-level rules.

The retailer must come from the call session (ADR-003); callers never pass one from a client.
While selling is paused (retailer irritated or worse, ADR-018), no suggestions are made.
"""

from sqlalchemy.orm import Session

from app.catalogue.service import list_products
from app.core.clock import Clock
from app.core.errors import AppError
from app.inventory.service import get_distributor_stock
from app.recommendations.cross_sell import CrossSellMap, load_cross_sell_map
from app.recommendations.engine import EngineInput, recommend
from app.recommendations.schemas import RecommendationConfig, RecommendationSet
from app.retailers.service import get_retailer_context


def get_recommendations(
    session: Session,
    clock: Clock,
    retailer_id: str,
    *,
    limit: int | None = None,
    include_cross_sell: bool = True,
    draft_skus: frozenset[str] = frozenset(),
    selling_paused: bool = False,
    cross_sell_cooldown: bool = False,
    config: RecommendationConfig | None = None,
    cmap: CrossSellMap | None = None,
) -> RecommendationSet:
    config = config or RecommendationConfig()
    if selling_paused:
        raise AppError(
            "SELLING_PAUSED",
            "Suggestions are paused because the retailer is upset.",
            http_status=409,
            retryable=False,
        )
    context = get_retailer_context(session, retailer_id, clock)
    products = {p.sku_id: p for p in list_products(session)}
    stock = get_distributor_stock(session, context.distributor_id)
    return recommend(
        EngineInput(
            context=context,
            products=products,
            stock=stock,
            cmap=cmap or load_cross_sell_map(),
            config=config,
            limit=limit if limit is not None else config.default_limit,
            include_cross_sell=include_cross_sell,
            cross_sell_cooldown=cross_sell_cooldown,
            draft_skus=draft_skus,
        )
    )
