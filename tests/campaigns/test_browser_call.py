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
                "quantity": 10,
                "selling_unit": "piece",
            }
        ]
        assert client.get("/call").status_code == 200


def test_http_refuses_do_not_call_and_malformed_ids(test_settings, db_engine):
    with TestClient(_app(test_settings, db_engine, FakeLLM([]))) as client:
        dnc = client.post("/api/v1/calls/browser", json={"retailer_id": "R001"})
        assert dnc.status_code == 409 and dnc.json()["error"]["code"] == "DO_NOT_CALL"
        bad = client.post("/api/v1/calls/browser", json={"retailer_id": "1; drop"})
        assert bad.status_code == 422
        extra = client.post("/api/v1/calls/browser", json={"retailer_id": "R002", "x": 1})
        assert extra.status_code == 422
