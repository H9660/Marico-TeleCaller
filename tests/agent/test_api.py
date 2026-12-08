"""The text channel over HTTP and WebSocket, on committed data (plan M8)."""

import pytest
from fastapi.testclient import TestClient

from app.agent.llm import FakeLLM, Reply, ToolCall, ToolCalls
from app.main import create_app
from tests.campaigns.conftest import at
from tests.campaigns.helpers import live_session

pytestmark = pytest.mark.db


def _app(test_settings, db_engine, llm):
    return create_app(
        test_settings, clock=at(18), engine=db_engine, llm=llm, turn_timeout_seconds=5.0
    )


@pytest.fixture
def live_call(committed):
    with committed() as session, session.begin():
        return live_session(session, "R002", at(18))


def test_open_and_turn_over_http(test_settings, db_engine, committed, live_call):
    llm = FakeLLM(
        [
            Reply("Namaste. Kya main Sharma ji se baat kar raha hoon?"),
            ToolCalls(
                (ToolCall(id="c1", name="find_products", arguments={"text": "Parachute 500 ml"}),)
            ),
            Reply("Ji, Parachute 500 ml mil jayega."),
        ]
    )
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        opened = client.post(f"/api/v1/conversations/{live_call}/open")
        assert opened.status_code == 200
        assert opened.json()["reply"].startswith("Namaste")

        turned = client.post(
            f"/api/v1/conversations/{live_call}/turns",
            json={"utterance": "Parachute 500 ml chahiye"},
        )
        assert turned.status_code == 200
        body = turned.json()
        assert body["reply"] == "Ji, Parachute 500 ml mil jayega."
        assert body["tool_calls"][0] == {
            "name": "find_products",
            "ok": True,
            "code": "OK",
            "latency_ms": body["tool_calls"][0]["latency_ms"],
        }

        state = client.get(f"/api/v1/conversations/{live_call}/state").json()
        assert state["sentiment_level"] == "CALM" and state["ended"] is False
        assert state["tool_calls"][0]["name"] == "find_products"


def test_a_turn_before_opening_is_refused(test_settings, db_engine, live_call):
    with TestClient(_app(test_settings, db_engine, FakeLLM([Reply("x")]))) as client:
        response = client.post(
            f"/api/v1/conversations/{live_call}/turns", json={"utterance": "haan"}
        )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "CONVERSATION_NOT_OPEN"


def test_unknown_fields_and_empty_text_are_rejected(test_settings, db_engine, live_call):
    with TestClient(_app(test_settings, db_engine, FakeLLM([Reply("x")]))) as client:
        client.post(f"/api/v1/conversations/{live_call}/open")
        extra = client.post(
            f"/api/v1/conversations/{live_call}/turns",
            json={"utterance": "haan", "retailer_id": "R001"},
        )
        empty = client.post(f"/api/v1/conversations/{live_call}/turns", json={"utterance": ""})
    assert extra.status_code == 422 and empty.status_code == 422


def test_websocket_chat_round_trip(test_settings, db_engine, live_call):
    llm = FakeLLM([Reply("Namaste."), Reply("Ji, bataiye.")])
    with TestClient(_app(test_settings, db_engine, llm)) as client:
        client.post(f"/api/v1/conversations/{live_call}/open")
        with client.websocket_connect(f"/api/v1/conversations/{live_call}/ws") as ws:
            ws.send_json({"utterance": "haan bolo"})
            reply = ws.receive_json()
            ws.send_json({"utterance": 42})
            error = ws.receive_json()
    assert reply["reply"] == "Ji, bataiye."
    assert error == {"error": {"code": "INVALID_REQUEST"}}


def test_websocket_reports_business_errors_and_stays_open(test_settings, db_engine, live_call):
    with (
        TestClient(_app(test_settings, db_engine, FakeLLM([Reply("x")]))) as client,
        client.websocket_connect(f"/api/v1/conversations/{live_call}/ws") as ws,
    ):
        ws.send_json({"utterance": "haan"})  # not opened yet
        error = ws.receive_json()
        ws.send_json({"utterance": "haan"})
        assert "error" in ws.receive_json()  # the socket stays open after an error
    assert error["error"]["code"] == "CONVERSATION_NOT_OPEN"


def test_demo_page_is_served(test_settings, db_engine):
    with TestClient(_app(test_settings, db_engine, FakeLLM([]))) as client:
        response = client.get("/demo")
    assert response.status_code == 200
    assert "Text channel" in response.text


def test_without_a_model_the_turn_gets_the_controlled_fallback(test_settings, db_engine, live_call):
    """The running app has no model configured: the retailer hears the fallback, not an error."""
    from app.main import create_app as build

    client = TestClient(build(test_settings, clock=at(18), engine=db_engine))
    with client:
        client.post(f"/api/v1/conversations/{live_call}/open")
        body = client.post(
            f"/api/v1/conversations/{live_call}/turns", json={"utterance": "haan"}
        ).json()
    assert body["fallback_used"] is True
    assert "takneeki" in body["reply"]
