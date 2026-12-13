"""Order service: draft lifecycle, validation, confirmation and idempotent submission (M5).

Backend owns the truth (ADR-001): the language model can only ask for these operations.
Every mutating call locks the draft row, so edits and submissions on one draft are
serialised. Functions flush but never commit; the caller commits, or rolls back on error.
Order value uses Distributor_Billing_Price_INR only (FR-12).
"""

import hashlib
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalogue.schemas import ProductInfo
from app.catalogue.service import get_product, get_products
from app.core.clock import Clock
from app.core.errors import AppError
from app.core.ids import IdPrefix, new_id
from app.inventory.schemas import Availability, StockCheck
from app.inventory.service import allocate, get_distributor_stock, release
from app.orders.adapters import DistributorOrderAdapter, OMSUnavailable
from app.orders.models import Confirmation, Order, OrderComplaint, OrderDraft, OrderDraftLine
from app.orders.schemas import (
    PRICE_BASIS,
    ComplaintItem,
    ComplaintView,
    ConfirmationView,
    DraftLine,
    DraftView,
    LineError,
    LineMode,
    OrderRecord,
    OrderSummary,
    RecordConfirmation,
    RecordItem,
    SubmitResult,
    ValidationResult,
)
from app.orders.state import DraftStatus, assert_transition
from app.retailers.service import get_distributor_id

MAX_IDEMPOTENCY_KEY_LENGTH = 64


# --- helpers -----------------------------------------------------------------------------


def _load(session: Session, draft_id: str, *, lock: bool = False) -> OrderDraft:
    draft = session.get(OrderDraft, draft_id, with_for_update=lock)
    if draft is None:
        raise AppError(
            "DRAFT_NOT_FOUND",
            "That order draft does not exist.",
            http_status=404,
            details={"draft_id": draft_id},
        )
    return draft


def _check_version(draft: OrderDraft, expected_version: int) -> None:
    if expected_version != draft.version:
        raise AppError(
            "DRAFT_VERSION_CONFLICT",
            "The order changed after it was read back. Read it back again.",
            http_status=409,
            details={"expected_version": expected_version, "current_version": draft.version},
        )


def _lines(session: Session, draft_id: str) -> list[OrderDraftLine]:
    return list(
        session.scalars(
            select(OrderDraftLine)
            .where(OrderDraftLine.draft_id == draft_id)
            .order_by(OrderDraftLine.sku_id)
        )
    )


def _move(draft: OrderDraft, target: DraftStatus, clock: Clock) -> None:
    assert_transition(draft.status, target)  # raises INVALID_TRANSITION
    draft.status = target.value
    draft.updated_at = clock.now()


SUBMISSION_PENDING = "SUBMISSION_PENDING"
SUBMIT_ATTEMPTS = 3  # tries with the same key before a submission is left pending (M12)


def submission_key(draft_id: str, version: int) -> str:
    """The idempotency key of one draft version, made by the backend, never by the model:
    every retry of the same confirmed order uses the same key (ADR-005)."""
    return "SUB_" + hashlib.sha256(f"{draft_id}:{version}".encode()).hexdigest()[:40]


def _refuse_if_pending(draft: OrderDraft) -> None:
    """A confirmed order whose submission went unanswered may already be with the distributor.
    It cannot change until a retry settles it, or it could be placed twice (M12)."""
    if draft.failure_code == SUBMISSION_PENDING:
        raise AppError(
            SUBMISSION_PENDING,
            "This order is being confirmed with the distributor and cannot change now.",
            http_status=409,
            retryable=True,
        )


def _touch(draft: OrderDraft, clock: Clock) -> None:
    """A content change: new version, and any earlier failure no longer applies."""
    draft.version += 1
    draft.failure_code = None
    draft.updated_at = clock.now()


def _view(session: Session, draft: OrderDraft) -> DraftView:
    return DraftView(
        draft_id=draft.draft_id,
        retailer_id=draft.retailer_id,
        distributor_id=draft.distributor_id,
        call_session_id=draft.call_session_id,
        status=draft.status,
        version=draft.version,
        failure_code=draft.failure_code,
        cancel_reason=draft.cancel_reason,
        lines=[
            DraftLine(
                sku_id=line.sku_id,
                quantity=line.quantity,
                selling_unit=line.selling_unit,
                unit_resolution=line.unit_resolution,
            )
            for line in _lines(session, draft.draft_id)
        ],
    )


def _line_errors(
    line: OrderDraftLine, product: ProductInfo | None, stock: StockCheck | None
) -> list[LineError]:
    if product is None:
        return [LineError(sku_id=line.sku_id, code="UNKNOWN_SKU")]
    errors: list[LineError] = []
    if line.selling_unit != product.selling_unit:
        errors.append(
            LineError(
                sku_id=line.sku_id,
                code="INVALID_UNIT",
                detail={"expected": product.selling_unit, "given": line.selling_unit},
            )
        )
    if line.quantity < product.moq_units:
        errors.append(
            LineError(sku_id=line.sku_id, code="BELOW_MOQ", detail={"moq_units": product.moq_units})
        )
    price = product.distributor_billing_price_inr
    if price is None or price < 0:
        errors.append(LineError(sku_id=line.sku_id, code="PRICE_UNAVAILABLE"))
    if stock is None or stock.availability == Availability.NOT_STOCKED:
        errors.append(LineError(sku_id=line.sku_id, code="NOT_STOCKED"))
    elif stock.available_units == 0:
        errors.append(LineError(sku_id=line.sku_id, code="OUT_OF_STOCK"))
    elif line.quantity > stock.available_units:
        errors.append(
            LineError(
                sku_id=line.sku_id,
                code="INSUFFICIENT_STOCK",
                detail={"available_units": stock.available_units, "requested": line.quantity},
            )
        )
    return errors


def _fail(
    session: Session, draft: OrderDraft, clock: Clock, code: str, detail: dict
) -> SubmitResult:
    _move(draft, DraftStatus.FAILED, clock)
    draft.failure_code = code
    session.flush()
    return SubmitResult(status="FAILED", failure_code=code, detail=detail)


def _build_record(
    draft: OrderDraft,
    lines: list[OrderDraftLine],
    products: dict[str, ProductInfo],
    confirmation: Confirmation,
    clock: Clock,
) -> OrderRecord:
    items: list[RecordItem] = []
    total = Decimal(0)
    for line in lines:
        product = products[line.sku_id]
        price = product.distributor_billing_price_inr
        line_value = Decimal(line.quantity) * price
        total += line_value
        items.append(
            RecordItem(
                sku_id=line.sku_id,
                product_name=product.product_name,
                pack_size=product.pack_size,
                quantity=line.quantity,
                selling_unit=line.selling_unit,
                unit_price_inr=price,
                line_value_inr=line_value,
                unit_resolution=line.unit_resolution,
            )
        )
    return OrderRecord(
        order_id=new_id(IdPrefix.ORDER),
        retailer_id=draft.retailer_id,
        distributor_id=draft.distributor_id,
        call_session_id=draft.call_session_id,
        items=items,
        order_value_inr=total,
        price_basis=PRICE_BASIS,
        confirmation=RecordConfirmation(
            confirmation_id=confirmation.confirmation_id,
            draft_version=confirmation.draft_version,
            confirmed_at=confirmation.confirmed_at,
        ),
        submitted_at=clock.now(),
    )


# --- drafts and lines --------------------------------------------------------------------


def create_draft(
    session: Session, clock: Clock, retailer_id: str, *, call_session_id: str | None = None
) -> DraftView:
    """A new, empty draft at the retailer's mapped distributor (ADR-004: EMPTY, version 1)."""
    now = clock.now()
    draft = OrderDraft(
        draft_id=new_id(IdPrefix.ORDER_DRAFT),
        retailer_id=retailer_id,
        distributor_id=get_distributor_id(session, retailer_id),  # RETAILER_NOT_FOUND
        call_session_id=call_session_id,
        status=DraftStatus.EMPTY.value,
        version=1,
        created_at=now,
        updated_at=now,
    )
    session.add(draft)
    session.flush()
    return _view(session, draft)


def get_draft(session: Session, draft_id: str) -> DraftView:
    return _view(session, _load(session, draft_id))


def upsert_line(
    session: Session,
    clock: Clock,
    draft_id: str,
    *,
    sku_id: str,
    quantity: int,
    selling_unit: str,
    expected_version: int,
    unit_resolution: str = "EXPLICIT",
    mode: LineMode = LineMode.SET,
) -> DraftView:
    """Add a SKU line, or change it. SET replaces the quantity; ADD adds to it (C-10)."""
    draft = _load(session, draft_id, lock=True)
    _refuse_if_pending(draft)
    _check_version(draft, expected_version)
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
        raise AppError(
            "INVALID_QUANTITY",
            "The quantity must be a whole number greater than zero.",
            details={"quantity": quantity},
        )
    product = get_product(session, sku_id)  # UNKNOWN_SKU
    if selling_unit != product.selling_unit:
        raise AppError(
            "INVALID_UNIT",
            "That selling unit does not match the product.",
            details={"expected": product.selling_unit, "given": selling_unit},
        )
    _move(draft, DraftStatus.DRAFT, clock)  # refused once confirmed, submitted or cancelled
    line = session.get(OrderDraftLine, (draft_id, sku_id))
    if line is None:
        session.add(
            OrderDraftLine(
                draft_id=draft_id,
                sku_id=sku_id,
                quantity=quantity,
                selling_unit=selling_unit,
                unit_resolution=unit_resolution,
            )
        )
    else:
        line.quantity = line.quantity + quantity if mode == LineMode.ADD else quantity
        line.selling_unit = selling_unit
        line.unit_resolution = unit_resolution
    _touch(draft, clock)
    session.flush()
    return _view(session, draft)


def remove_line(
    session: Session, clock: Clock, draft_id: str, sku_id: str, *, expected_version: int
) -> DraftView:
    draft = _load(session, draft_id, lock=True)
    _refuse_if_pending(draft)
    _check_version(draft, expected_version)
    line = session.get(OrderDraftLine, (draft_id, sku_id))
    if line is None:
        raise AppError(
            "LINE_NOT_FOUND",
            "That product is not in the order.",
            http_status=404,
            details={"sku_id": sku_id},
        )
    _move(draft, DraftStatus.DRAFT, clock)
    session.delete(line)
    _touch(draft, clock)
    session.flush()
    return _view(session, draft)


def cancel_draft(
    session: Session,
    clock: Clock,
    draft_id: str,
    *,
    reason: str,
    expected_version: int | None = None,
) -> DraftView:
    """Close an order that is still open (C-7: e.g. reason DISCONNECTED)."""
    draft = _load(session, draft_id, lock=True)
    _refuse_if_pending(draft)
    if expected_version is not None:
        _check_version(draft, expected_version)
    _move(draft, DraftStatus.CANCELLED, clock)
    draft.cancel_reason = reason
    _touch(draft, clock)
    session.flush()
    return _view(session, draft)


# --- validation and confirmation ---------------------------------------------------------


def validate_draft(
    session: Session, clock: Clock, draft_id: str, *, expected_version: int
) -> ValidationResult:
    """Check every line against the catalogue and the retailer's distributor stock.

    A valid draft moves to AWAITING_CONFIRMATION, ready for read-back. An invalid one returns
    to DRAFT with line errors. Re-validating an awaiting draft drops its read-back first.
    """
    draft = _load(session, draft_id, lock=True)
    _refuse_if_pending(draft)
    _check_version(draft, expected_version)
    if draft.status == DraftStatus.EMPTY:
        raise AppError(
            "EMPTY_DRAFT", "Add at least one product before validating.", http_status=409
        )
    if draft.status == DraftStatus.AWAITING_CONFIRMATION:
        _move(draft, DraftStatus.DRAFT, clock)
    _move(draft, DraftStatus.VALIDATING, clock)

    lines = _lines(session, draft_id)
    errors: list[LineError] = []
    value = Decimal(0)
    if not lines:
        errors.append(LineError(sku_id=None, code="EMPTY_DRAFT"))
    else:
        skus = {line.sku_id for line in lines}
        products = get_products(session, skus)
        stock = get_distributor_stock(session, draft.distributor_id, skus)
        for line in lines:
            line_errors = _line_errors(line, products.get(line.sku_id), stock.get(line.sku_id))
            errors.extend(line_errors)
            if not line_errors:
                value += (
                    Decimal(line.quantity) * products[line.sku_id].distributor_billing_price_inr
                )

    valid = not errors
    _move(draft, DraftStatus.AWAITING_CONFIRMATION if valid else DraftStatus.DRAFT, clock)
    session.flush()
    return ValidationResult(
        valid=valid,
        draft_version=draft.version,
        status=draft.status,
        errors=errors,
        order_value_inr=value if valid else None,
        inventory_checked_at=clock.now(),
    )


def confirm_draft(
    session: Session, clock: Clock, draft_id: str, *, expected_version: int
) -> ConfirmationView:
    """Record the retailer's explicit yes to this exact draft version (ADR-005)."""
    draft = _load(session, draft_id, lock=True)
    _refuse_if_pending(draft)
    _check_version(draft, expected_version)
    _move(draft, DraftStatus.CONFIRMED, clock)  # only from AWAITING_CONFIRMATION
    confirmation = Confirmation(
        confirmation_id=new_id(IdPrefix.CONFIRMATION),
        draft_id=draft_id,
        draft_version=draft.version,
        confirmed_at=clock.now(),
    )
    session.add(confirmation)
    draft.confirmation_id = confirmation.confirmation_id
    session.flush()
    return ConfirmationView(
        confirmation_id=confirmation.confirmation_id,
        draft_id=draft_id,
        draft_version=confirmation.draft_version,
        confirmed_at=confirmation.confirmed_at,
    )


# --- submission --------------------------------------------------------------------------


def submit_draft(
    session: Session,
    clock: Clock,
    adapter: DistributorOrderAdapter,
    draft_id: str,
    *,
    expected_version: int,
    idempotency_key: str,
) -> SubmitResult:
    """Submit a confirmed draft exactly once per idempotency key (ADR-005, NFR-13).

    - Repeating the same key returns the original order and touches nothing.
    - Stock is re-checked and taken under lock. If it is no longer there, the draft fails
      with INSUFFICIENT_STOCK and no order is created (the agent must read back a new order).
    - If the order system times out, the stock is released and PROVIDER_TIMEOUT is raised
      as retryable. Nothing is left half-done.
    """
    if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise AppError("INVALID_REQUEST", "An idempotency key of 1-64 characters is required.")

    draft = _load(session, draft_id, lock=True)  # serialises concurrent submissions

    existing = session.scalar(select(Order).where(Order.idempotency_key == idempotency_key))
    if existing is not None:
        if existing.draft_id != draft_id:
            raise AppError(
                "IDEMPOTENCY_CONFLICT",
                "That idempotency key was already used for a different order.",
                http_status=409,
            )
        return SubmitResult(status="SUBMITTED", order=OrderRecord.model_validate(existing.record))

    _check_version(draft, expected_version)
    if draft.status == DraftStatus.SUBMITTED:
        raise AppError("ALREADY_SUBMITTED", "This order was already submitted.", http_status=409)
    if draft.status != DraftStatus.CONFIRMED:
        raise AppError(
            "ORDER_NOT_CONFIRMED",
            "The order must be read back and confirmed before it can be submitted.",
            http_status=409,
            details={"status": draft.status},
        )
    confirmation = (
        session.get(Confirmation, draft.confirmation_id) if draft.confirmation_id else None
    )
    if confirmation is None or confirmation.draft_version != draft.version:
        raise AppError(
            "DRAFT_VERSION_CONFLICT",
            "The confirmation no longer matches the order. Read it back again.",
            http_status=409,
        )

    lines = _lines(session, draft_id)
    requests = {line.sku_id: line.quantity for line in lines}
    shortfalls = allocate(session, draft.distributor_id, requests)
    if shortfalls:
        return _fail(
            session,
            draft,
            clock,
            "INSUFFICIENT_STOCK",
            {
                "shortfalls": [
                    {
                        "sku_id": s.sku_id,
                        "requested": s.requested_units,
                        "available": s.available_units,
                    }
                    for s in shortfalls
                ]
            },
        )

    products = get_products(session, set(requests))
    for line in lines:
        product = products.get(line.sku_id)
        if product is None or product.distributor_billing_price_inr is None:
            release(session, draft.distributor_id, requests)
            code = "UNKNOWN_SKU" if product is None else "PRICE_UNAVAILABLE"
            return _fail(session, draft, clock, code, {"sku_id": line.sku_id})

    record = _build_record(draft, lines, products, confirmation, clock)
    try:
        ack = adapter.submit(record, idempotency_key)
    except OMSUnavailable as exc:
        release(session, draft.distributor_id, requests)
        raise AppError(
            "PROVIDER_TIMEOUT",
            "The order system did not respond. Retry with the same key.",
            http_status=503,
            retryable=True,
        ) from exc
    if not ack.accepted:
        release(session, draft.distributor_id, requests)
        return _fail(session, draft, clock, "OMS_REJECTED", {"reason": ack.reason})

    session.add(
        Order(
            order_id=record.order_id,
            draft_id=draft_id,
            confirmation_id=confirmation.confirmation_id,
            idempotency_key=idempotency_key,
            retailer_id=draft.retailer_id,
            distributor_id=draft.distributor_id,
            order_value_inr=record.order_value_inr,
            distributor_ack_id=ack.ack_id or "",
            record=record.model_dump(mode="json"),
            submitted_at=record.submitted_at,
        )
    )
    _move(draft, DraftStatus.SUBMITTED, clock)
    draft.failure_code = None
    session.flush()
    return SubmitResult(status="SUBMITTED", order=record)


def get_order(session: Session, order_id: str) -> OrderRecord:
    order = session.get(Order, order_id)
    if order is None:
        raise AppError(
            "ORDER_NOT_FOUND",
            "That order does not exist.",
            http_status=404,
            details={"order_id": order_id},
        )
    return OrderRecord.model_validate(order.record)


def order_ids_for_call(session: Session, call_session_id: str) -> list[str]:
    """IDs of the orders submitted during one call, oldest first."""
    return list(
        session.scalars(
            select(Order.order_id)
            .join(OrderDraft, OrderDraft.draft_id == Order.draft_id)
            .where(OrderDraft.call_session_id == call_session_id)
            .order_by(Order.submitted_at, Order.order_id)
        )
    )


def register_complaint(
    session: Session,
    clock: Clock,
    *,
    retailer_id: str,
    call_session_id: str,
    order_id: str | None,
    issue_type: str,
    items: list[ComplaintItem],
    description: str,
) -> ComplaintView:
    """Record a retailer's complaint about an earlier order and mark that order disputed.

    With an `order_id` the order must be this retailer's, every product must be in it, and the
    ordered quantity is taken from the order itself. Without one (an order from before this
    system) the caller supplies what the history says. The order's record is not changed."""
    if order_id is not None:
        order = session.get(Order, order_id, with_for_update=True)
        if order is None or order.retailer_id != retailer_id:
            raise AppError(
                "ORDER_NOT_FOUND", "That is not one of this retailer's orders.", http_status=404
            )
        ordered = {i.sku_id: i.quantity for i in OrderRecord.model_validate(order.record).items}
        unknown = [i.sku_id for i in items if i.sku_id not in ordered]
        if unknown:
            raise AppError(
                "SKU_NOT_IN_ORDER",
                "That product was not in the order.",
                details={"sku_id": unknown[0]},
            )
        items = [i.model_copy(update={"ordered_quantity": ordered[i.sku_id]}) for i in items]
        order.complaint_status = "DISPUTED"
    row = OrderComplaint(
        complaint_id=new_id(IdPrefix.COMPLAINT),
        retailer_id=retailer_id,
        order_id=order_id,
        call_session_id=call_session_id,
        issue_type=issue_type,
        items=[i.model_dump() for i in items],
        description=description[:500],
        status="OPEN",
        created_at=clock.now(),
    )
    session.add(row)
    session.flush()
    return _complaint(row)


def _complaint(row: OrderComplaint) -> ComplaintView:
    return ComplaintView(
        complaint_id=row.complaint_id,
        order_id=row.order_id,
        issue_type=row.issue_type,
        items=[ComplaintItem.model_validate(i) for i in row.items],
        description=row.description,
        status=row.status,
        created_at=row.created_at,
    )


def has_complaint(session: Session, call_session_id: str) -> bool:
    return (
        session.scalar(
            select(OrderComplaint.complaint_id)
            .where(OrderComplaint.call_session_id == call_session_id)
            .limit(1)
        )
        is not None
    )


def list_complaints(session: Session, retailer_id: str) -> list[ComplaintView]:
    """One retailer's complaints, newest first."""
    rows = session.scalars(
        select(OrderComplaint)
        .where(OrderComplaint.retailer_id == retailer_id)
        .order_by(OrderComplaint.created_at.desc(), OrderComplaint.complaint_id.desc())
    )
    return [_complaint(row) for row in rows]


def list_order_summaries(
    session: Session, *, retailer_id: str | None = None, limit: int = 100
) -> list[OrderSummary]:
    """As list_orders, with each order's complaint status."""
    query = select(Order).order_by(Order.submitted_at.desc(), Order.order_id.desc()).limit(limit)
    if retailer_id is not None:
        query = query.where(Order.retailer_id == retailer_id)
    return [
        OrderSummary.model_validate({**row.record, "complaint_status": row.complaint_status})
        for row in session.scalars(query)
    ]


def list_orders(
    session: Session, *, retailer_id: str | None = None, limit: int = 100
) -> list[OrderRecord]:
    """Orders placed through calls, newest first; one retailer's only if `retailer_id` is given."""
    query = select(Order).order_by(Order.submitted_at.desc(), Order.order_id.desc()).limit(limit)
    if retailer_id is not None:
        query = query.where(Order.retailer_id == retailer_id)
    return [OrderRecord.model_validate(row.record) for row in session.scalars(query)]


def recent_orders(session: Session, retailer_id: str, limit: int = 3) -> list[OrderRecord]:
    """The retailer's most recent orders placed through calls, newest first."""
    return list_orders(session, retailer_id=retailer_id, limit=limit)


# --- unanswered submissions (M12) ---------------------------------------------------------


def submit_with_retries(
    session: Session, clock: Clock, adapter: DistributorOrderAdapter, draft_id: str
) -> SubmitResult:
    """Submit the confirmed draft, retrying with the same key while the order system does not
    answer. If it never answers, the order may or may not have reached it: the draft stays
    CONFIRMED, is marked SUBMISSION_PENDING and is retried later with the same key
    (`retry_pending_submissions`). Business failures are returned at once, never retried."""
    draft = _load(session, draft_id)
    key = submission_key(draft_id, draft.version)
    for _ in range(SUBMIT_ATTEMPTS):
        try:
            with session.begin_nested():  # a timeout rolls back its own attempt only
                return submit_draft(
                    session,
                    clock,
                    adapter,
                    draft_id,
                    expected_version=draft.version,
                    idempotency_key=key,
                )
        except AppError as exc:
            if exc.code != "PROVIDER_TIMEOUT":
                raise
    mark_submission_pending(session, clock, draft_id)
    return SubmitResult(
        status="PENDING", failure_code=SUBMISSION_PENDING, detail={"attempts": SUBMIT_ATTEMPTS}
    )


def mark_submission_pending(session: Session, clock: Clock, draft_id: str) -> DraftView:
    """A confirmed order that was not (or not knowingly) submitted: retried later with its own
    key (M12). Only a confirmed draft qualifies."""
    draft = _load(session, draft_id, lock=True)
    if draft.status != DraftStatus.CONFIRMED:
        raise AppError(
            "ORDER_NOT_CONFIRMED",
            "Only a confirmed order can wait for submission.",
            http_status=409,
        )
    draft.failure_code = SUBMISSION_PENDING
    draft.updated_at = clock.now()
    session.flush()
    return _view(session, draft)


def pending_submissions(session: Session) -> list[str]:
    """Drafts whose submission went unanswered, oldest first."""
    return list(
        session.scalars(
            select(OrderDraft.draft_id)
            .where(
                OrderDraft.status == DraftStatus.CONFIRMED,
                OrderDraft.failure_code == SUBMISSION_PENDING,
            )
            .order_by(OrderDraft.updated_at)
        )
    )


def retry_pending_submissions(
    session: Session, clock: Clock, adapter: DistributorOrderAdapter, *, limit: int = 20
) -> dict[str, str]:
    """Retry unanswered submissions with their original keys. Returns draft ID -> status:
    SUBMITTED, FAILED (a business failure, e.g. the stock went) or PENDING (still no answer)."""
    results: dict[str, str] = {}
    for draft_id in pending_submissions(session)[:limit]:
        draft = _load(session, draft_id, lock=True)
        draft.failure_code = None  # let submit_draft through; restored if still unanswered
        result = submit_with_retries(session, clock, adapter, draft_id)
        results[draft_id] = result.status
    return results


# --- reporting (M14) ----------------------------------------------------------------------


def orders_by_call(session: Session, session_ids: set[str]) -> dict[str, list[OrderRecord]]:
    """Orders placed on each call, in one query."""
    if not session_ids:
        return {}
    rows = session.execute(
        select(OrderDraft.call_session_id, Order.record)
        .join(Order, Order.draft_id == OrderDraft.draft_id)
        .where(OrderDraft.call_session_id.in_(session_ids))
        .order_by(Order.submitted_at)
    ).all()
    result: dict[str, list[OrderRecord]] = {}
    for call_id, record in rows:
        result.setdefault(call_id, []).append(OrderRecord.model_validate(record))
    return result


def submission_problems_by_call(session: Session, session_ids: set[str]) -> dict[str, list[str]]:
    """Failure codes of drafts that were confirmed but not placed (FAILED, or a submission
    still pending), per call, in one query."""
    if not session_ids:
        return {}
    rows = session.execute(
        select(OrderDraft.call_session_id, OrderDraft.failure_code).where(
            OrderDraft.call_session_id.in_(session_ids),
            OrderDraft.failure_code.is_not(None),
            OrderDraft.status.in_([DraftStatus.FAILED.value, DraftStatus.CONFIRMED.value]),
        )
    ).all()
    result: dict[str, list[str]] = {}
    for call_id, code in rows:
        result.setdefault(call_id, []).append(code)
    return result
