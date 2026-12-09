"""M12: an order system that does not answer, with fake adapters that time out, lose their
reply, or reject (NFR-13/15). Exactly one order reaches the distributor, whatever happens."""

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.inventory.models import DistributorInventory
from app.orders import service as orders
from app.orders.adapters import MockOrderAdapter, OMSUnavailable
from app.orders.models import Order
from tests.orders.test_lifecycle import D001, _add, _confirmed, _stock

pytestmark = pytest.mark.db


def _orders_for(session, draft_id):
    return list(session.scalars(select(Order).where(Order.draft_id == draft_id)))


def test_a_lost_reply_is_retried_with_the_same_key_and_places_one_order(db_session, fixed_clock):
    """The order system took the order but its answer never came: the retry with the same
    key gets the original answer back, not a second order."""
    adapter = MockOrderAdapter()
    adapter.lose_ack_next = 1
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    before = _stock(db_session, "P001")

    result = orders.submit_with_retries(db_session, fixed_clock, adapter, view.draft_id)

    assert result.status == "SUBMITTED"
    assert len(adapter.received) == 1  # the distributor holds exactly one order
    assert {key for key, _ in adapter.received} == {
        orders.submission_key(view.draft_id, view.version)
    }
    assert len(_orders_for(db_session, view.draft_id)) == 1
    assert _stock(db_session, "P001") == before - 10
    assert orders.get_draft(db_session, view.draft_id).failure_code is None


def test_an_order_system_that_never_answers_leaves_the_order_pending(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    adapter.fail_next = [OMSUnavailable("timeout")] * orders.SUBMIT_ATTEMPTS
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    before = _stock(db_session, "P001")

    result = orders.submit_with_retries(db_session, fixed_clock, adapter, view.draft_id)

    assert (result.status, result.failure_code) == ("PENDING", "SUBMISSION_PENDING")
    draft = orders.get_draft(db_session, view.draft_id)
    assert (draft.status, draft.failure_code) == ("CONFIRMED", "SUBMISSION_PENDING")
    assert _orders_for(db_session, view.draft_id) == [] and _stock(db_session, "P001") == before
    assert orders.pending_submissions(db_session) == [view.draft_id]


def test_a_pending_order_cannot_change_until_it_is_settled(db_session, fixed_clock):
    """It may already be with the distributor: a change could place it twice."""
    adapter = MockOrderAdapter()
    adapter.fail_next = [OMSUnavailable("timeout")] * orders.SUBMIT_ATTEMPTS
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    orders.submit_with_retries(db_session, fixed_clock, adapter, view.draft_id)

    pending = orders.get_draft(db_session, view.draft_id)
    for change in (
        lambda: _add(db_session, fixed_clock, pending, "P001", 12, "piece"),
        lambda: orders.cancel_draft(db_session, fixed_clock, view.draft_id, reason="DISCONNECTED"),
        lambda: orders.validate_draft(
            db_session, fixed_clock, view.draft_id, expected_version=pending.version
        ),
    ):
        with pytest.raises(AppError) as exc:
            change()
        assert exc.value.code == "SUBMISSION_PENDING" and exc.value.retryable is True


def test_a_pending_order_is_placed_once_when_the_order_system_returns(db_session, fixed_clock):
    """The worst case: every attempt reached the distributor but every answer was lost. The
    later retry, with the same key, still leaves exactly one order."""
    adapter = MockOrderAdapter()
    adapter.lose_ack_next = orders.SUBMIT_ATTEMPTS
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    before = _stock(db_session, "P001")
    assert orders.submit_with_retries(db_session, fixed_clock, adapter, view.draft_id).status == (
        "PENDING"
    )

    assert orders.retry_pending_submissions(db_session, fixed_clock, adapter) == {
        view.draft_id: "SUBMITTED"
    }
    assert len(adapter.received) == 1 and len(_orders_for(db_session, view.draft_id)) == 1
    assert _stock(db_session, "P001") == before - 10
    assert orders.pending_submissions(db_session) == []
    assert orders.retry_pending_submissions(db_session, fixed_clock, adapter) == {}


def test_a_retry_that_still_gets_no_answer_stays_pending(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    adapter.fail_next = [OMSUnavailable("timeout")] * (2 * orders.SUBMIT_ATTEMPTS)
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    orders.submit_with_retries(db_session, fixed_clock, adapter, view.draft_id)
    assert orders.retry_pending_submissions(db_session, fixed_clock, adapter) == {
        view.draft_id: "PENDING"
    }
    assert orders.pending_submissions(db_session) == [view.draft_id]


def test_a_pending_order_whose_stock_went_fails_on_retry_and_is_not_placed(db_session, fixed_clock):
    """Mock data: the stock is sold elsewhere while the order system is down."""
    adapter = MockOrderAdapter()
    adapter.fail_next = [OMSUnavailable("timeout")] * orders.SUBMIT_ATTEMPTS
    view = _confirmed(db_session, fixed_clock, [("P007", 5, "5-litre pack")])
    orders.submit_with_retries(db_session, fixed_clock, adapter, view.draft_id)
    db_session.get(DistributorInventory, (D001, "P007")).available_stock_units = 2
    db_session.flush()

    assert orders.retry_pending_submissions(db_session, fixed_clock, adapter) == {
        view.draft_id: "FAILED"
    }
    assert adapter.received == [] and _orders_for(db_session, view.draft_id) == []
    assert orders.get_draft(db_session, view.draft_id).failure_code == "INSUFFICIENT_STOCK"


def test_a_rejection_is_a_business_failure_and_is_never_retried(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    adapter.reject_reason = "Distributor closed for the day"
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    result = orders.submit_with_retries(db_session, fixed_clock, adapter, view.draft_id)
    assert (result.status, result.failure_code) == ("FAILED", "OMS_REJECTED")
    assert len(adapter.received) == 1  # asked once, not three times


def test_the_retry_flag_separates_transient_from_business_errors(db_session, fixed_clock):
    adapter = MockOrderAdapter()
    adapter.fail_next = [OMSUnavailable("timeout")]
    view = _confirmed(db_session, fixed_clock, [("P001", 10, "piece")])
    key = orders.submission_key(view.draft_id, view.version)
    with pytest.raises(AppError) as transient:
        orders.submit_draft(
            db_session,
            fixed_clock,
            adapter,
            view.draft_id,
            expected_version=view.version,
            idempotency_key=key,
        )
    with pytest.raises(AppError) as business:
        orders.submit_draft(
            db_session,
            fixed_clock,
            adapter,
            view.draft_id,
            expected_version=view.version + 1,
            idempotency_key=key,
        )
    assert (transient.value.code, transient.value.retryable) == ("PROVIDER_TIMEOUT", True)
    assert (business.value.code, business.value.retryable) == ("DRAFT_VERSION_CONFLICT", False)
