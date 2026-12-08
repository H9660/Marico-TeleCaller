"""Draft lifecycle, validation, confirmation and idempotent submission (M5 acceptance)."""

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.inventory.models import DistributorInventory
from app.orders import service as orders
from app.orders.adapters import MockOrderAdapter, OMSUnavailable
from app.orders.models import Confirmation, Order
from app.orders.schemas import LineMode
from app.retailers.models import Retailer

pytestmark = pytest.mark.db

RETAILER = "R002"  # distributor D001
D001 = "D001"


def _stock(session, sku, distributor=D001):
    return session.get(DistributorInventory, (distributor, sku)).available_stock_units


def _add(session, clock, view, sku, qty, unit, mode=LineMode.SET):
    return orders.upsert_line(
        session,
        clock,
        view.draft_id,
        sku_id=sku,
        quantity=qty,
        selling_unit=unit,
        mode=mode,
        expected_version=view.version,
    )


def _confirmed(session, clock, lines, retailer=RETAILER):
    view = orders.create_draft(session, clock, retailer)
    for sku, qty, unit in lines:
        view = _add(session, clock, view, sku, qty, unit)
    result = orders.validate_draft(session, clock, view.draft_id, expected_version=view.version)
    assert result.valid, result.errors
    orders.confirm_draft(session, clock, view.draft_id, expected_version=view.version)
    return view


def _submit(session, clock, adapter, view, key="key-1"):
    return orders.submit_draft(
        session,
        clock,
        adapter,
        view.draft_id,
        expected_version=view.version,
        idempotency_key=key,
    )


# --- drafts and lines --------------------------------------------------------------------


def test_new_draft_is_empty_version_one_at_the_mapped_distributor(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    assert (view.status, view.version, view.lines) == ("EMPTY", 1, [])
    assert view.distributor_id == D001


def test_first_line_moves_empty_to_draft_and_bumps_version(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")
    assert (view.status, view.version) == ("DRAFT", 2)


def test_changing_a_quantity_replaces_the_line_cs04(db_session, fixed_clock):
    """CS04: 10 -> 15 before confirmation gives one line of 15."""
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")
    view = _add(db_session, fixed_clock, view, "P001", 15, "piece")
    assert [(line.sku_id, line.quantity) for line in view.lines] == [("P001", 15)]


def test_add_mode_adds_only_when_asked(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")
    view = _add(db_session, fixed_clock, view, "P001", 5, "piece", mode=LineMode.ADD)
    assert view.lines[0].quantity == 15


def test_remove_line(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")
    view = _add(db_session, fixed_clock, view, "P002", 4, "piece")
    view = orders.remove_line(
        db_session, fixed_clock, view.draft_id, "P001", expected_version=view.version
    )
    assert [line.sku_id for line in view.lines] == ["P002"]
    with pytest.raises(AppError) as exc:
        orders.remove_line(
            db_session, fixed_clock, view.draft_id, "P001", expected_version=view.version
        )
    assert exc.value.code == "LINE_NOT_FOUND"


def test_stale_version_is_rejected(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    _add(db_session, fixed_clock, view, "P001", 10, "piece")  # version is now 2
    with pytest.raises(AppError) as exc:
        _add(db_session, fixed_clock, view, "P002", 1, "piece")  # still believes version 1
    assert exc.value.code == "DRAFT_VERSION_CONFLICT"
    assert exc.value.details == {"expected_version": 1, "current_version": 2}


@pytest.mark.parametrize(
    ("sku", "qty", "unit", "code"),
    [
        ("P999", 1, "piece", "UNKNOWN_SKU"),
        ("P001", 1, "box", "INVALID_UNIT"),
        ("P001", 0, "piece", "INVALID_QUANTITY"),
        ("P001", -2, "piece", "INVALID_QUANTITY"),
        ("P001", 2.5, "piece", "INVALID_QUANTITY"),
        ("P001", True, "piece", "INVALID_QUANTITY"),
    ],
)
def test_bad_lines_are_rejected_before_anything_changes(
    db_session, fixed_clock, sku, qty, unit, code
):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    with pytest.raises(AppError) as exc:
        _add(db_session, fixed_clock, view, sku, qty, unit)
    assert exc.value.code == code
    assert orders.get_draft(db_session, view.draft_id).version == 1


# --- validation --------------------------------------------------------------------------


def test_valid_draft_is_priced_at_billing_price(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")  # 176 each
    view = _add(db_session, fixed_clock, view, "P006", 3, "1-litre pack")  # 168 each
    result = orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=view.version
    )
    assert result.valid and result.errors == []
    assert result.order_value_inr == 10 * 176 + 3 * 168  # 2264, never MRP
    assert result.price_basis == "DISTRIBUTOR_BILLING_PRICE_INR"
    assert orders.get_draft(db_session, view.draft_id).status == "AWAITING_CONFIRMATION"


def test_insufficient_stock_returns_to_draft_with_the_available_quantity(db_session, fixed_clock):
    assert _stock(db_session, "P007") == 7
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P007", 8, "5-litre pack")
    result = orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=view.version
    )
    assert not result.valid and result.order_value_inr is None
    assert result.errors[0].code == "INSUFFICIENT_STOCK"
    assert result.errors[0].detail == {"available_units": 7, "requested": 8}
    assert orders.get_draft(db_session, view.draft_id).status == "DRAFT"


def test_out_of_stock_at_the_retailers_distributor(db_session, fixed_clock):
    """P006 is out of stock at D005 and available at D001: the mapping decides."""
    d005_retailer = db_session.scalar(
        select(Retailer.retailer_id)
        .where(Retailer.distributor_id == "D005")
        .order_by(Retailer.retailer_id)
        .limit(1)
    )
    view = orders.create_draft(db_session, fixed_clock, d005_retailer)
    view = _add(db_session, fixed_clock, view, "P006", 1, "1-litre pack")
    result = orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=view.version
    )
    assert [e.code for e in result.errors] == ["OUT_OF_STOCK"]


def test_empty_draft_cannot_be_validated(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    with pytest.raises(AppError) as exc:
        orders.validate_draft(db_session, fixed_clock, view.draft_id, expected_version=1)
    assert exc.value.code == "EMPTY_DRAFT"


def test_cannot_confirm_without_read_back(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")
    with pytest.raises(AppError) as exc:
        orders.confirm_draft(db_session, fixed_clock, view.draft_id, expected_version=view.version)
    assert exc.value.code == "INVALID_TRANSITION"


# --- confirmation ------------------------------------------------------------------------


def test_change_after_read_back_invalidates_the_confirmation_cs17(db_session, fixed_clock):
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    changed = _add(db_session, fixed_clock, view, "P001", 12, "piece")
    assert (changed.status, changed.version) == ("DRAFT", view.version + 1)
    with pytest.raises(AppError) as exc:
        orders.confirm_draft(db_session, fixed_clock, view.draft_id, expected_version=view.version)
    assert exc.value.code == "DRAFT_VERSION_CONFLICT"


def test_confirmation_records_the_exact_version(db_session, fixed_clock):
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    row = db_session.scalar(select(Confirmation).where(Confirmation.draft_id == view.draft_id))
    assert row.draft_version == view.version


def test_submit_without_confirmation_creates_no_order(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")
    orders.validate_draft(db_session, fixed_clock, view.draft_id, expected_version=view.version)
    before = _stock(db_session, "P001")
    with pytest.raises(AppError) as exc:
        _submit(db_session, fixed_clock, MockOrderAdapter(), view)
    assert exc.value.code == "ORDER_NOT_CONFIRMED"
    assert db_session.scalar(select(Order).where(Order.draft_id == view.draft_id)) is None
    assert _stock(db_session, "P001") == before


def test_submit_with_a_stale_version_is_rejected(db_session, fixed_clock):
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    adapter = MockOrderAdapter()
    with pytest.raises(AppError) as exc:
        orders.submit_draft(
            db_session,
            fixed_clock,
            adapter,
            view.draft_id,
            expected_version=view.version + 1,
            idempotency_key="k",
        )
    assert exc.value.code == "DRAFT_VERSION_CONFLICT"
    assert adapter.received == []


# --- submission --------------------------------------------------------------------------


def test_successful_submission_writes_the_record_and_takes_stock(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    before = {"P001": _stock(db_session, "P001"), "P006": _stock(db_session, "P006")}
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece"), ("P006", 3, "1-litre pack")])
    result = _submit(db_session, fixed_clock, adapter, view)

    assert result.status == "SUBMITTED"
    record = result.order
    assert (record.schema_version, record.retailer_id, record.distributor_id) == (
        "1.0",
        RETAILER,
        D001,
    )
    assert record.delivery_date is None
    assert record.confirmation.draft_version == view.version
    assert record.order_value_inr == 2264
    assert [(i.sku_id, i.quantity, i.unit_price_inr, i.line_value_inr) for i in record.items] == [
        ("P001", 10, 176, 1760),
        ("P006", 3, 168, 504),
    ]
    assert _stock(db_session, "P001") == before["P001"] - 10
    assert _stock(db_session, "P006") == before["P006"] - 3
    assert orders.get_draft(db_session, view.draft_id).status == "SUBMITTED"
    assert orders.get_order(db_session, record.order_id) == record
    assert len(adapter.received) == 1


def test_order_matches_the_confirmed_draft_100_percent(db_session, fixed_clock):
    """Plan M5 invariant: the submitted order equals the confirmed draft version."""
    lines = [("P002", 4, "piece"), ("P011", 6, "sachet")]
    view = _confirmed(db_session, fixed_clock, lines)
    record = _submit(db_session, fixed_clock, MockOrderAdapter(), view).order
    assert [(i.sku_id, i.quantity, i.selling_unit) for i in record.items] == [
        (sku, qty, unit) for sku, qty, unit in sorted(lines)
    ]
    assert sum(i.line_value_inr for i in record.items) == record.order_value_inr


def test_repeating_the_same_key_returns_the_original_without_side_effects(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    before = _stock(db_session, "P001")
    first = _submit(db_session, fixed_clock, adapter, view, key="same")
    second = _submit(db_session, fixed_clock, adapter, view, key="same")
    assert first.order.order_id == second.order.order_id
    assert len(adapter.received) == 1
    assert _stock(db_session, "P001") == before - 10
    assert db_session.scalars(select(Order).where(Order.draft_id == view.draft_id)).all() != []


def test_same_key_on_another_draft_is_a_conflict(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    first = _confirmed(db_session, fixed_clock, [("P001", 1, "piece")])
    _submit(db_session, fixed_clock, adapter, first, key="shared")
    second = _confirmed(db_session, fixed_clock, [("P002", 1, "piece")])
    with pytest.raises(AppError) as exc:
        _submit(db_session, fixed_clock, adapter, second, key="shared")
    assert exc.value.code == "IDEMPOTENCY_CONFLICT"


def test_a_new_key_on_a_submitted_draft_is_refused(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    view = _confirmed(db_session, fixed_clock, [("P001", 1, "piece")])
    _submit(db_session, fixed_clock, adapter, view, key="first")
    with pytest.raises(AppError) as exc:
        _submit(db_session, fixed_clock, adapter, view, key="second")
    assert exc.value.code == "ALREADY_SUBMITTED"
    assert len(adapter.received) == 1


def test_stock_taken_between_confirm_and_submit_fails_without_an_order(db_session, fixed_clock):
    view = _confirmed(db_session, fixed_clock, [("P007", 5, "5-litre pack")])
    db_session.get(
        DistributorInventory, (D001, "P007")
    ).available_stock_units = 3  # someone else bought
    db_session.flush()
    adapter = MockOrderAdapter()
    result = _submit(db_session, fixed_clock, adapter, view)

    assert (result.status, result.failure_code) == ("FAILED", "INSUFFICIENT_STOCK")
    assert result.detail["shortfalls"] == [{"sku_id": "P007", "requested": 5, "available": 3}]
    assert result.order is None and adapter.received == []
    assert _stock(db_session, "P007") == 3
    assert db_session.scalar(select(Order).where(Order.draft_id == view.draft_id)) is None
    failed = orders.get_draft(db_session, view.draft_id)
    assert (failed.status, failed.failure_code) == ("FAILED", "INSUFFICIENT_STOCK")


def test_failed_order_can_be_reopened_read_back_and_submitted(db_session, fixed_clock):
    """C-8: a stock change builds a new draft version that needs a new read-back."""
    view = _confirmed(db_session, fixed_clock, [("P007", 5, "5-litre pack")])
    db_session.get(DistributorInventory, (D001, "P007")).available_stock_units = 3
    db_session.flush()
    _submit(db_session, fixed_clock, MockOrderAdapter(), view)

    failed = orders.get_draft(db_session, view.draft_id)
    reopened = _add(db_session, fixed_clock, failed, "P007", 3, "5-litre pack")
    assert (reopened.status, reopened.failure_code) == ("DRAFT", None)
    result = orders.validate_draft(
        db_session, fixed_clock, view.draft_id, expected_version=reopened.version
    )
    assert result.valid
    orders.confirm_draft(db_session, fixed_clock, view.draft_id, expected_version=reopened.version)
    submitted = _submit(db_session, fixed_clock, MockOrderAdapter(), reopened, key="retry")
    assert submitted.status == "SUBMITTED"
    assert _stock(db_session, "P007") == 0


def test_order_system_timeout_releases_stock_and_is_retryable(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    adapter.fail_next.append(OMSUnavailable("timeout"))
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    before = _stock(db_session, "P001")

    with pytest.raises(AppError) as exc:
        _submit(db_session, fixed_clock, adapter, view, key="k")
    assert exc.value.code == "PROVIDER_TIMEOUT" and exc.value.retryable is True
    assert _stock(db_session, "P001") == before
    assert orders.get_draft(db_session, view.draft_id).status == "CONFIRMED"

    retried = _submit(db_session, fixed_clock, adapter, view, key="k")
    assert retried.status == "SUBMITTED"
    assert _stock(db_session, "P001") == before - 10
    assert len(adapter.received) == 1


def test_order_system_rejection_releases_stock_and_fails(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    adapter.reject_reason = "Distributor closed for the day"
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    before = _stock(db_session, "P001")
    result = _submit(db_session, fixed_clock, adapter, view)
    assert (result.status, result.failure_code) == ("FAILED", "OMS_REJECTED")
    assert _stock(db_session, "P001") == before
    assert db_session.scalar(select(Order).where(Order.draft_id == view.draft_id)) is None


# --- cancellation ------------------------------------------------------------------------


def test_cancelled_draft_records_reason_and_cannot_be_edited(db_session, fixed_clock):
    view = orders.create_draft(db_session, fixed_clock, RETAILER)
    view = _add(db_session, fixed_clock, view, "P001", 10, "piece")
    cancelled = orders.cancel_draft(db_session, fixed_clock, view.draft_id, reason="DISCONNECTED")
    assert (cancelled.status, cancelled.cancel_reason) == ("CANCELLED", "DISCONNECTED")
    with pytest.raises(AppError) as exc:
        _add(db_session, fixed_clock, cancelled, "P002", 1, "piece")
    assert exc.value.code == "INVALID_TRANSITION"


def test_submitted_order_cannot_be_cancelled(db_session, fixed_clock):
    view = _confirmed(db_session, fixed_clock, [("P001", 1, "piece")])
    _submit(db_session, fixed_clock, MockOrderAdapter(), view)
    with pytest.raises(AppError) as exc:
        orders.cancel_draft(db_session, fixed_clock, view.draft_id, reason="DISCONNECTED")
    assert exc.value.code == "INVALID_TRANSITION"
