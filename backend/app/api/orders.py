"""Orders placed through calls, read-only, for the orders page (api_design §9).

Each order is the canonical record the distributor integration received (ADR-016), so the page
shows exactly what was submitted: products, quantities, prices and the confirmation.
"""

from fastapi import APIRouter, FastAPI, Query, Request

from app.orders import service as orders
from app.orders.schemas import OrderRecord, OrderSummary

router = APIRouter(prefix="/orders", tags=["orders"])
MAX_ORDERS = 500


@router.get("", response_model=list[OrderSummary])
def list_orders(
    request: Request,
    retailer_id: str | None = Query(default=None, pattern=r"^R\d{3}$"),
    limit: int = Query(default=200, ge=1, le=MAX_ORDERS),
) -> list[OrderSummary]:
    """Newest first; optionally one retailer's (workbook ID, e.g. R002). Each order carries its
    complaint status; the record inside is the one the distributor received."""
    with request.app.state.session_factory() as session:
        return orders.list_order_summaries(session, retailer_id=retailer_id, limit=limit)


@router.get("/{order_id}", response_model=OrderRecord)
def get_order(order_id: str, request: Request) -> OrderRecord:
    with request.app.state.session_factory() as session:
        return orders.get_order(session, order_id)  # ORDER_NOT_FOUND, 404


def retry_pending_submissions_once(app: FastAPI) -> dict[str, str]:
    """One pass over unanswered submissions, in its own transaction (M12)."""
    state = app.state
    with state.session_factory() as session, session.begin():
        return orders.retry_pending_submissions(session, state.clock, state.order_adapter)


@router.post("/retry-pending")
def retry_pending(request: Request) -> dict[str, dict[str, str]]:
    """Retry now the orders whose submission went unanswered, each with its own key (M12).
    The app also does this in the background. Returns draft ID -> SUBMITTED, FAILED or
    PENDING."""
    return {"results": retry_pending_submissions_once(request.app)}
