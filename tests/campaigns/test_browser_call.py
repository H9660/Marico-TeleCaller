"""Browser calls: the demo channel (plan 7.0, 2026-12-09). An operator picks a retailer and the
backend creates the live session; do-not-call always holds; test calls never use the cap."""

import pytest
from fastapi.testclient import TestClient

from app.agent.llm import FakeLLM, Reply, ToolCall, ToolCalls
from app.campaigns import service as campaigns
from app.campaigns.models import CallAttempt, CallJob
from app.core.errors import AppError
from app.main import create_app
from app.retailers import service as retailers
from app.retailers.models import PurchaseHistory
from tests.campaigns.conftest import at

pytestmark = pytest.mark.db
DND = {"R001", "R025", "R082"}  # the workbook's do-not-call retailers


def test_a_browser_call_is_live_at_once_and_never_uses_the_cap(db_session):
    clock = at(11)
    before = campaigns.attempts_for(db_session, "R002")
    view = campaigns.start_browser_call(db_session, clock, "R002")
    assert view.status == "ACTIVE" and view.retailer_id == "R002" and view.outcome is None
    attempt = db_session.get(CallAttempt, view.attempt_id)
    assert attempt.counts_toward_cap is False and attempt.outcome == "ANSWERED"
    job = db_session.get(CallJob, attempt.job_id)
    assert job.status == "DONE" and job.note == "BROWSER_CALL"
    # Rehearsing the demo many times never exhausts the outreach cap (ADR-003).
    for _ in range(5):
        campaigns.start_browser_call(db_session, clock, "R002")
    assert campaigns.attempts_for(db_session, "R002") == before


@pytest.mark.parametrize("retailer_id", sorted(DND))
def test_do_not_call_retailers_can_never_be_called(db_session, retailer_id):
    with pytest.raises(AppError) as err:
        campaigns.start_browser_call(db_session, at(11), retailer_id)
    assert err.value.code == "DO_NOT_CALL" and err.value.http_status == 409


def test_an_unknown_retailer_is_refused(db_session):
    with pytest.raises(AppError) as err:
        campaigns.start_browser_call(db_session, at(11), "R999")
    assert err.value.code == "RETAILER_NOT_FOUND"


def test_a_retailer_who_asked_during_a_call_is_then_refused(db_session):
    """Mock data: DND set mid-session (CS16) blocks the next browser call."""
    campaigns.start_browser_call(db_session, at(11), "R003")
    retailers.set_do_not_call(db_session, "R003")
    with pytest.raises(AppError):
        campaigns.start_browser_call(db_session, at(11), "R003")


def test_a_retailer_with_no_purchase_history_can_be_called(db_session):
    """Mock data: the workbook has history for everyone; a new retailer has none."""
    db_session.execute(
        PurchaseHistory.__table__.delete().where(PurchaseHistory.retailer_id == "R004")
    )
    view = campaigns.start_browser_call(db_session, at(11), "R004")
    assert view.status == "ACTIVE"


def test_the_retailer_list_flags_do_not_call(db_session):
    rows = retailers.list_retailers(db_session)
    assert [r.retailer_id for r in rows] == sorted(r.retailer_id for r in rows)
    assert {r.retailer_id for r in rows if r.do_not_call} == DND
    r002 = next(r for r in rows if r.retailer_id == "R002")
    assert r002.display_name == "Modern Kirana Store" and r002.preferred_language == "Hindi"


def test_the_retailer_list_is_one_query(db_session, count_queries):
    with count_queries() as counted:
        retailers.list_retailers(db_session)
    assert counted.n == 1


def _app(test_settings, db_engine, llm):
    return create_app(
        test_settings, clock=at(18), engine=db_engine, llm=llm, turn_timeout_seconds=5.0
    )


def test_start_a_call_over_http_and_watch_its_state(test_settings, db_engine, committed):
    llm = FakeLLM(
        [
            Reply("Namaste. Kya main Modern Kirana Store se baat kar rahi hoon?"),
            ToolCalls(
                (
                    ToolCall(
                        id="c1",
                        name="update_order_draft",
                        arguments={"sku_id": "P001", "quantity": 10, "selling_unit": "piece"},
                    ),
                )
            ),
            Reply("Ji, Parachute 500 ml ke 10 piece likh liye."),
        ]
    )
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        listed = client.get("/api/v1/calls/retailers")
        assert listed.status_code == 200 and len(listed.json()) > 0
        assert {"outlet_type", "segment", "do_not_call"} <= set(listed.json()[0])

        started = client.post("/api/v1/calls/browser", json={"retailer_id": "R002"})
        assert started.status_code == 201
        session_id = started.json()["session_id"]
        assert started.json() == {
            "session_id": session_id,
            "retailer_id": "R002",
            "status": "ACTIVE",
        }

        assert client.post(f"/api/v1/conversations/{session_id}/open").status_code == 200
        client.post(
            f"/api/v1/conversations/{session_id}/turns",
            json={"utterance": "Haan ji, Parachute 500 ml ke 10 piece"},
        )
        state = client.get(f"/api/v1/conversations/{session_id}/state").json()
        assert state["retailer_id"] == "R002" and state["outcome"] is None
        assert [t["speaker"] for t in state["turns"]] == ["AGENT", "RETAILER", "AGENT"]
        assert state["items"] == [
            {
                "sku_id": "P001",
                "product": "Parachute Coconut Oil 500 ml",
                "product_name": "Parachute Coconut Oil",
                "pack_size": "500 ml",
                "quantity": 10,
                "selling_unit": "piece",
                "line_value_inr": "1760.00",  # 10 x the billing price, as the order record
                "stock": "AVAILABLE",
            }
        ]
        assert state["identity"] == "CONFIRMED" and state["suggested"] == []
        assert [
            (t["turn_no"], t["speaker"], t["language"], t["fallback"]) for t in state["turns"]
        ] == [
            (1, "AGENT", "Hindi", False),
            (2, "RETAILER", "Hindi", False),
            (2, "AGENT", "Hindi", False),
        ]
        assert state["order_value_inr"] == "1760.00" and state["order_submitted"] is False
        assert client.get("/call").status_code == 200


def test_http_refuses_do_not_call_and_malformed_ids(test_settings, db_engine):
    with TestClient(_app(test_settings, db_engine, FakeLLM([]))) as client:
        dnc = client.post("/api/v1/calls/browser", json={"retailer_id": "R001"})
        assert dnc.status_code == 409 and dnc.json()["error"]["code"] == "DO_NOT_CALL"
        bad = client.post("/api/v1/calls/browser", json={"retailer_id": "1; drop"})
        assert bad.status_code == 422
        extra = client.post("/api/v1/calls/browser", json={"retailer_id": "R002", "x": 1})
        assert extra.status_code == 422


def test_the_order_panel_keeps_the_submitted_order_and_its_total(
    test_settings, db_engine, committed
):
    """Once submitted, the draft is cleared for a next order; the panel shows the order as
    placed, with its value, instead of going empty (live-call finding, 2026-12-09)."""

    def call(name, **arguments):
        return ToolCalls((ToolCall(id=f"c_{name}", name=name, arguments=arguments),))

    llm = FakeLLM(
        [
            Reply("Namaste."),
            call("update_order_draft", sku_id="P001", quantity=10, selling_unit="piece"),
            call("validate_order"),
            Reply("Parachute 500 ml, 10 piece. Confirm karun?"),
            call("record_order_confirmation"),
            call("submit_order"),
            Reply("Order lag gaya hai."),
        ]
    )
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        session_id = client.post("/api/v1/calls/browser", json={"retailer_id": "R002"}).json()[
            "session_id"
        ]
        client.post(f"/api/v1/conversations/{session_id}/open")
        turns = f"/api/v1/conversations/{session_id}/turns"
        client.post(turns, json={"utterance": "Haan ji, Parachute 500 ml ke 10 piece"})
        done = client.post(turns, json={"utterance": "haan, confirm kar do"}).json()
        assert done["submitted_order"] is not None and done["draft"] is None

        state = client.get(f"/api/v1/conversations/{session_id}/state").json()
        assert state["order_submitted"] is True
        assert state["order_value_inr"] == "1760.00"
        assert [(i["product"], i["quantity"], i["line_value_inr"]) for i in state["items"]] == [
            ("Parachute Coconut Oil 500 ml", 10, "1760.00")
        ]


def test_the_state_shows_notes_languages_suggestions_and_stock(test_settings, db_engine, committed):
    """The demo page's transcript notes and order rows (Figma design, 2026-12-10): a language
    switch, selling paused and an escalation become notes at their turn; open suggestions are
    listed; a line the distributor cannot cover is marked."""

    def call(name, **arguments):
        return ToolCalls((ToolCall(id=f"c_{name}", name=name, arguments=arguments),))

    llm = FakeLLM(
        [
            Reply("Namaste."),
            call("update_order_draft", sku_id="P001", quantity=10, selling_unit="piece"),
            call("validate_order"),
            Reply("Read back. Confirm?"),
            Reply("Sure, in English."),
            call("escalate_to_human", reason_code="HUMAN_REQUESTED", summary="Asked for a person."),
            Reply("Connecting you."),
        ]
    )
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        session_id = client.post("/api/v1/calls/browser", json={"retailer_id": "R003"}).json()[
            "session_id"
        ]
        turns = f"/api/v1/conversations/{session_id}/turns"
        client.post(f"/api/v1/conversations/{session_id}/open")
        client.post(turns, json={"utterance": "Haan ji, Parachute 500 ml ke 10 piece"})
        client.post(turns, json={"utterance": "English mein baat karo"})
        client.post(turns, json={"utterance": "Baar baar mat pucho, kisi insaan se baat karao"})
        state = client.get(f"/api/v1/conversations/{session_id}/state").json()

    languages = {(t["turn_no"], t["speaker"]): t["language"] for t in state["turns"]}
    assert languages[(2, "AGENT")] == "Hindi" and languages[(3, "AGENT")] == "English"
    assert [(n["turn_no"], n["kind"]) for n in state["notes"]] == [
        (3, "LANGUAGE"),
        (4, "SELLING_PAUSED"),
        (4, "ESCALATED"),
    ]
    assert state["notes"][0]["text"] == "Language switched: Hindi → English"
    assert state["notes"][1]["text"] == "Selling paused: retailer irritated"
    # The suggestions made at the read-back were paused (declined) when the retailer got upset.
    assert state["suggested"] == []


def test_the_order_panel_lists_open_suggestions_and_marks_short_stock(
    test_settings, db_engine, committed
):
    """Mock data: the distributor holds only 5 of the 10 ordered; the committed fixture reloads
    the workbook afterwards."""
    from app.inventory.models import DistributorInventory

    def call(name, **arguments):
        return ToolCalls((ToolCall(id=f"c_{name}", name=name, arguments=arguments),))

    llm = FakeLLM(
        [
            Reply("Namaste."),
            call("update_order_draft", sku_id="P001", quantity=10, selling_unit="piece"),
            call("validate_order"),
            Reply("Read back with a suggestion. Confirm?"),
        ]
    )
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        session_id = client.post("/api/v1/calls/browser", json={"retailer_id": "R003"}).json()[
            "session_id"
        ]
        client.post(f"/api/v1/conversations/{session_id}/open")
        client.post(
            f"/api/v1/conversations/{session_id}/turns",
            json={"utterance": "Haan ji, Parachute 500 ml ke 10 piece"},
        )
        state = client.get(f"/api/v1/conversations/{session_id}/state").json()
        assert state["suggested"], "R003's first read-back carries suggestions"
        assert all(s["product_name"] and s["pack_size"] for s in state["suggested"])
        assert "P001" not in {s["sku_id"] for s in state["suggested"]}

        with committed() as session, session.begin():
            distributor = state["draft"]["distributor_id"]
            session.get(DistributorInventory, (distributor, "P001")).available_stock_units = 5
        short = client.get(f"/api/v1/conversations/{session_id}/state").json()
        assert short["items"][0]["stock"] == "SHORT"
