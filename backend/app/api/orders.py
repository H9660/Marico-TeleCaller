"""Orders placed through calls, read-only, for the orders page (api_design §9).

Each order is the canonical record the distributor integration received (ADR-016), so the page
shows exactly what was submitted: products, quantities, prices and the confirmation.
"""

from fastapi import APIRouter, Query, Request

from app.orders import service as orders
from app.orders.schemas import OrderRecord

router = APIRouter(prefix="/orders", tags=["orders"])
MAX_ORDERS = 500


@router.get("", response_model=list[OrderRecord])
def list_orders(
    request: Request,
    retailer_id: str | None = Query(default=None, pattern=r"^R\d{3}$"),
    limit: int = Query(default=200, ge=1, le=MAX_ORDERS),
) -> list[OrderRecord]:
    """Newest first; optionally one retailer's (workbook ID, e.g. R002)."""
    with request.app.state.session_factory() as session:
        return orders.list_orders(session, retailer_id=retailer_id, limit=limit)


@router.get("/{order_id}", response_model=OrderRecord)
def get_order(order_id: str, request: Request) -> OrderRecord:
    with request.app.state.session_factory() as session:
        return orders.get_order(session, order_id)  # ORDER_NOT_FOUND, 404
