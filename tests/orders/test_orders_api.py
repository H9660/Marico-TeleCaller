"""The orders page and its API: every order placed through a call, newest first (2026-12-10).

Orders are placed over HTTP with a scripted model, so what is listed is exactly what a call
submitted. Committed data; the committed fixture clears it afterwards.
"""

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.agent.llm import FakeLLM, Reply, ToolCall, ToolCalls
from app.agent.models import Conversation
from app.main import create_app
from app.orders import service as orders
from app.orders.schemas import ComplaintItem
from tests.campaigns.conftest import at


def _call(name, **arguments):
    return ToolCalls((ToolCall(id=f"c_{name}", name=name, arguments=arguments),))


def _place(client, retailer_id: str, sku_id: str, quantity: int) -> str:
    """One browser call that builds, confirms and submits an order; returns its order ID."""
    session_id = client.post("/api/v1/calls/browser", json={"retailer_id": retailer_id}).json()[
        "session_id"
    ]
    turns = f"/api/v1/conversations/{session_id}/turns"
    client.post(f"/api/v1/conversations/{session_id}/open")
    client.post(turns, json={"utterance": "Haan ji, order likhiye"})
    done = client.post(turns, json={"utterance": "haan, confirm kar do"}).json()
    return done["submitted_order"]["order_id"]


def _llm_for(orders: list[tuple[str, int]]) -> FakeLLM:
    steps = []
    for sku_id, quantity in orders:
        steps += [
            Reply("Namaste."),
            _call("update_order_draft", sku_id=sku_id, quantity=quantity, selling_unit="piece"),
            _call("validate_order"),
            Reply("Read back. Confirm?"),
            _call("record_order_confirmation"),
            _call("submit_order"),
            Reply("Order placed."),
        ]
    return FakeLLM(steps)


def _app(test_settings, db_engine, llm):
    return create_app(
        test_settings, clock=at(18), engine=db_engine, llm=llm, turn_timeout_seconds=5.0
    )


def test_orders_are_listed_newest_first_with_their_items(test_settings, db_engine, committed):
    llm = _llm_for([("P001", 10), ("P001", 4)])
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        assert client.get("/api/v1/orders").json() == []
        first = _place(client, "R002", "P001", 10)
        client.app.state.clock = at(18, 5)  # a later order, so "newest first" is decided
        second = _place(client, "R003", "P001", 4)

        listed = client.get("/api/v1/orders").json()
        assert [o["order_id"] for o in listed] == [second, first]
        assert listed[1]["retailer_id"] == "R002"
        assert listed[1]["items"][0]["product_name"] == "Parachute Coconut Oil"
        assert listed[1]["items"][0]["quantity"] == 10
        assert listed[1]["order_value_inr"] == "1760.00"
        assert listed[1]["confirmation"]["status"] == "CONFIRMED"

        only_r002 = client.get("/api/v1/orders", params={"retailer_id": "R002"}).json()
        assert [o["order_id"] for o in only_r002] == [first]
        assert len(client.get("/api/v1/orders", params={"limit": 1}).json()) == 1

        one = client.get(f"/api/v1/orders/{first}")
        assert one.status_code == 200 and one.json()["order_id"] == first
        assert client.get("/orders").status_code == 200


def test_orders_api_refuses_bad_input_and_unknown_orders(test_settings, db_engine, committed):
    with TestClient(_app(test_settings, db_engine, FakeLLM([]))) as client:
        assert client.get("/api/v1/orders", params={"retailer_id": "R2"}).status_code == 422
        assert client.get("/api/v1/orders", params={"limit": 0}).status_code == 422
        missing = client.get("/api/v1/orders/ORD_DOES_NOT_EXIST")
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "ORDER_NOT_FOUND"
        assert client.get("/static/call/theme.css").status_code == 200


def test_hanging_up_a_text_call_settles_it_once(test_settings, db_engine, committed):
    """M12: the operator's Hang up on a text call is a disconnect: the order being built is
    cancelled and the outcome recorded; a second hang-up changes nothing."""
    llm = FakeLLM(
        [
            Reply("Namaste."),
            _call("update_order_draft", sku_id="P001", quantity=10, selling_unit="piece"),
            Reply("Ji, das piece."),
        ]
    )
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        session_id = client.post("/api/v1/calls/browser", json={"retailer_id": "R002"}).json()[
            "session_id"
        ]
        client.post(f"/api/v1/conversations/{session_id}/open")
        client.post(
            f"/api/v1/conversations/{session_id}/turns",
            json={"utterance": "Haan ji, Parachute ke das"},
        )
        first = client.post(f"/api/v1/conversations/{session_id}/hangup").json()
        again = client.post(f"/api/v1/conversations/{session_id}/hangup").json()
        state = client.get(f"/api/v1/conversations/{session_id}/state").json()

    assert first["outcome"] == "DISCONNECTED" and again["outcome"] is None
    assert state["ended"] and state["outcome"] == "DISCONNECTED"
    assert state["draft"]["status"] == "CANCELLED"  # nothing was placed
    assert state["items"] and state["order_submitted"] is False


def test_pending_submissions_are_retried_by_the_operator_endpoint(
    test_settings, db_engine, committed
):
    from app.orders.adapters import MockOrderAdapter, OMSUnavailable
    from app.orders.service import SUBMIT_ATTEMPTS

    adapter = MockOrderAdapter()
    adapter.fail_next = [OMSUnavailable("timeout")] * SUBMIT_ATTEMPTS
    app = create_app(
        test_settings,
        clock=at(18),
        engine=db_engine,
        llm=_llm_for([("P001", 10)]),
        order_adapter=adapter,
        turn_timeout_seconds=5.0,
    )
    with TestClient(app) as client:
        session_id = client.post("/api/v1/calls/browser", json={"retailer_id": "R002"}).json()[
            "session_id"
        ]
        turns = f"/api/v1/conversations/{session_id}/turns"
        client.post(f"/api/v1/conversations/{session_id}/open")
        client.post(turns, json={"utterance": "Haan ji, order likhiye"})
        done = client.post(turns, json={"utterance": "haan, confirm kar do"}).json()
        assert done["submitted_order"] is None and client.get("/api/v1/orders").json() == []

        retried = client.post("/api/v1/orders/retry-pending").json()["results"]
        assert list(retried.values()) == ["SUBMITTED"]
        placed = client.get("/api/v1/orders").json()
        assert len(placed) == 1 and placed[0]["call_session_id"] == session_id
        assert client.post("/api/v1/orders/retry-pending").json() == {"results": {}}


def test_a_disputed_order_is_marked_in_the_list_and_its_record_is_unchanged(
    test_settings, db_engine, committed
):
    """Owner, 2026-12-13: the Orders page shows Disputed. The status is in the list only; the
    record the distributor received stays as it was (ADR-022)."""

    llm = _llm_for([("P001", 10), ("P001", 4)])
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        disputed = _place(client, "R002", "P001", 10)
        _place(client, "R002", "P001", 4)
        before = client.get(f"/api/v1/orders/{disputed}").json()

        with sessionmaker(bind=db_engine)() as session, session.begin():
            call = session.scalar(
                select(Conversation.session_id).where(Conversation.retailer_id == "R002").limit(1)
            )
            orders.register_complaint(
                session,
                client.app.state.clock,
                retailer_id="R002",
                call_session_id=call,
                order_id=disputed,
                issue_type="WRONG_QUANTITY",
                items=[ComplaintItem(sku_id="P001", received_quantity=5, expected_quantity=10)],
                description="Only 5 arrived.",
            )

        listed = {o["order_id"]: o for o in client.get("/api/v1/orders?retailer_id=R002").json()}
        assert listed[disputed]["complaint_status"] == "DISPUTED"
        others = [o for oid, o in listed.items() if oid != disputed]
        assert others and all(o["complaint_status"] is None for o in others)
        after = client.get(f"/api/v1/orders/{disputed}").json()
        assert after == before  # the record is untouched, and it carries no status
        assert "complaint_status" not in after
