"""Concurrent submissions on real, committed Postgres data (NFR-13, no oversell).

These tests commit, so the fixture removes the orders they create and reloads the workbook
afterwards, restoring stock to the snapshot for every other test.
"""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import text

from app.core.clock import FixedClock
from app.core.db import make_session_factory
from app.ingestion.service import ingest_workbook
from app.inventory.models import DistributorInventory
from app.orders import service as orders
from app.orders.adapters import MockOrderAdapter
from app.orders.models import Order
from app.orders.schemas import LineMode
from tests.conftest import PINNED_NOW, WORKBOOK_PATH

pytestmark = pytest.mark.db


@pytest.fixture
def committed(db_engine):
    factory = make_session_factory(db_engine)
    yield factory
    with db_engine.begin() as conn:
        conn.execute(text("DELETE FROM orders"))
        conn.execute(text("DELETE FROM order_confirmations"))
        conn.execute(text("DELETE FROM order_drafts"))  # lines cascade
    with factory() as session, session.begin():
        ingest_workbook(session, WORKBOOK_PATH)  # restores stock to the snapshot


def _clock():
    return FixedClock(PINNED_NOW)


def _committed_confirmed_draft(factory, retailer, sku, qty, unit):
    with factory() as session, session.begin():
        clock = _clock()
        view = orders.create_draft(session, clock, retailer)
        view = orders.upsert_line(
            session,
            clock,
            view.draft_id,
            sku_id=sku,
            quantity=qty,
            selling_unit=unit,
            expected_version=view.version,
            mode=LineMode.SET,
        )
        assert orders.validate_draft(
            session, clock, view.draft_id, expected_version=view.version
        ).valid
        orders.confirm_draft(session, clock, view.draft_id, expected_version=view.version)
        return view.draft_id, view.version


def _run_submit(factory, adapter, draft_id, version, key):
    with factory() as session:
        try:
            with session.begin():
                return orders.submit_draft(
                    session,
                    _clock(),
                    adapter,
                    draft_id,
                    expected_version=version,
                    idempotency_key=key,
                )
        except Exception as exc:  # returned, so the test can inspect every outcome
            return exc


def _stock(factory, sku):
    with factory() as session:
        return session.get(DistributorInventory, ("D001", sku)).available_stock_units


def test_five_concurrent_submissions_with_one_key_create_exactly_one_order(committed):
    draft_id, version = _committed_confirmed_draft(committed, "R002", "P001", 10, "piece")
    before = _stock(committed, "P001")
    adapter = MockOrderAdapter()

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(
            pool.map(
                lambda _: _run_submit(committed, adapter, draft_id, version, "same-key"), range(5)
            )
        )

    assert not [r for r in results if isinstance(r, Exception)], results
    assert {r.status for r in results} == {"SUBMITTED"}
    assert len({r.order.order_id for r in results}) == 1
    with committed() as session:
        assert len(session.query(Order).filter(Order.draft_id == draft_id).all()) == 1
    assert len(adapter.received) == 1
    assert _stock(committed, "P001") == before - 10


def test_two_orders_racing_for_the_last_units_never_oversell(committed):
    """P007 has 7 units at D001. Two confirmed orders for 5 each: only one can ship."""
    assert _stock(committed, "P007") == 7
    draft_a, version_a = _committed_confirmed_draft(committed, "R002", "P007", 5, "5-litre pack")
    draft_b, version_b = _committed_confirmed_draft(committed, "R003", "P007", 5, "5-litre pack")
    adapter = MockOrderAdapter()

    with ThreadPoolExecutor(max_workers=2) as pool:
        future_a = pool.submit(_run_submit, committed, adapter, draft_a, version_a, "order-a")
        future_b = pool.submit(_run_submit, committed, adapter, draft_b, version_b, "order-b")
        outcomes = sorted([future_a.result(), future_b.result()], key=lambda r: r.status)

    assert all(not isinstance(o, Exception) for o in outcomes), outcomes
    assert [o.status for o in outcomes] == ["FAILED", "SUBMITTED"]
    assert outcomes[0].failure_code == "INSUFFICIENT_STOCK"
    assert _stock(committed, "P007") == 2  # 7 - 5, never negative
    assert len(adapter.received) == 1
