"""Reports over HTTP (M14): a browser call placed through the API shows up in the metrics and is
traceable by its session and its order. Committed data; the committed fixture clears it."""

from fastapi.testclient import TestClient

from app.agent.llm import FakeLLM, Reply, ToolCall, ToolCalls
from app.main import create_app
from tests.campaigns.conftest import at


def _call(name, **arguments):
    return ToolCalls((ToolCall(id=f"c_{name}", name=name, arguments=arguments),))


def test_metrics_and_trace_over_http(test_settings, db_engine, committed):
    llm = FakeLLM(
        [
            Reply("Namaste."),
            _call("update_order_draft", sku_id="P001", quantity=10, selling_unit="piece"),
            _call("validate_order"),
            Reply("Read back. Confirm?"),
            _call("record_order_confirmation"),
            _call("submit_order"),
            _call("end_call", outcome="ORDER_SUBMITTED"),
            Reply("Order placed."),
        ]
    )
    app = create_app(test_settings, clock=at(18), engine=db_engine, llm=llm, turn_timeout_seconds=5)
    with TestClient(app) as http:
        sid = http.post("/api/v1/calls/browser", json={"retailer_id": "R002"}).json()["session_id"]
        turns = f"/api/v1/conversations/{sid}/turns"
        http.post(f"/api/v1/conversations/{sid}/open")
        http.post(turns, json={"utterance": "Haan ji, Parachute ke das"})
        done = http.post(turns, json={"utterance": "haan, confirm kar do"}).json()
        order_id = done["submitted_order"]["order_id"]

        metrics = http.get("/api/v1/reports/metrics").json()
        assert (metrics["attempts"], metrics["answered_calls"], metrics["orders"]) == (1, 1, 1)
        assert metrics["conversion_rate"] == 1.0 and metrics["outcomes"] == {"ORDER_SUBMITTED": 1}
        assert (
            http.get("/api/v1/reports/metrics", params={"segment": "Nope"}).json()["attempts"] == 0
        )
        assert (
            http.get("/api/v1/reports/metrics", params={"distributor_id": "X"}).status_code == 422
        )
        none = http.get("/api/v1/campaigns/CMP_NONE/metrics").json()
        assert none["attempts"] == 0 and none["answer_rate"] is None

        by_order = http.get(f"/api/v1/reports/trace/{order_id}").json()
        by_session = http.get(f"/api/v1/reports/trace/{sid}").json()
        assert by_order["call"]["session_id"] == by_session["call"]["session_id"] == sid
        assert [o["order_id"] for o in by_session["orders"]] == [order_id]
        assert "submit_order" in [c["name"] for c in by_session["tool_calls"]]
        missing = http.get("/api/v1/reports/trace/SESSION_NOPE")
        assert missing.status_code == 404 and missing.json()["error"]["code"] == "CALL_NOT_FOUND"
        assert http.get("/reports").status_code == 200
