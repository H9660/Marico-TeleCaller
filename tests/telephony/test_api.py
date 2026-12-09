"""Phone calls over HTTP and the Exotel WebSocket (M13). Exotel is simulated from the contract
note; speech uses the fakes; nothing is dialled. Committed data, cleared afterwards."""

import json

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.agent.llm import FakeLLM, Reply, ToolCall, ToolCalls
from app.campaigns.models import CallSession
from app.main import create_app
from app.orders.models import OrderDraft
from app.telephony.client import FakeTelephonyClient
from app.telephony.models import TelephonyEvent
from app.voice.models import VoiceTurn
from app.voice.services import SpeechServices
from app.voice.speech import FakeSTT, FakeTTS
from tests.campaigns.conftest import at
from tests.telephony.test_service import phone_settings


def _app(test_settings, db_engine, llm, client):
    settings = phone_settings(test_settings, sarvam_api_key=SecretStr("sarvam"))
    app = create_app(
        settings,
        clock=at(18),
        engine=db_engine,
        llm=llm,
        telephony_client=client,
        turn_timeout_seconds=5.0,
    )
    app.state.speech = SpeechServices(stt=FakeSTT([]), tts=FakeTTS(seconds_per_char=0.001))
    return app


def _place(http, client):
    response = http.post("/api/v1/calls/phone", json={"retailer_id": "R002"})
    assert response.status_code == 201, response.text
    session_id = response.json()["session_id"]
    token = client.placed[-1].stream_url.split("/")[-1].split("?")[0]
    return session_id, token


def _session(committed, session_id):
    with committed() as s:
        return s.get(CallSession, session_id)


def test_channels_show_phone_and_retailer_ids_but_never_numbers(
    test_settings, db_engine, committed
):
    with TestClient(_app(test_settings, db_engine, FakeLLM([]), FakeTelephonyClient())) as http:
        body = http.get("/api/v1/calls/channels").json()
    assert body == {"phone": True, "phone_retailers": ["R001", "R002"], "phone_provider": "exotel"}
    assert "+91" not in json.dumps(body)


def test_without_exotel_settings_the_phone_is_off(test_settings, db_engine, committed):
    app = create_app(test_settings, clock=at(18), engine=db_engine, llm=FakeLLM([]))
    with TestClient(app) as http:
        assert http.get("/api/v1/calls/channels").json()["phone"] is False
        refused = http.post("/api/v1/calls/phone", json={"retailer_id": "R002"})
    assert (
        refused.status_code == 503 and refused.json()["error"]["code"] == "TELEPHONY_NOT_CONFIGURED"
    )


def test_a_refused_call_leaves_no_session(test_settings, db_engine, committed):
    from app.core.errors import AppError

    client = FakeTelephonyClient(fail=AppError("TELEPHONY_REJECTED", "no", http_status=502))
    with TestClient(_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        assert http.post("/api/v1/calls/phone", json={"retailer_id": "R002"}).status_code == 502
    with committed() as s:
        assert s.scalars(select(CallSession)).all() == []


def test_status_reports_need_the_call_token_and_apply_once(test_settings, db_engine, committed):
    client = FakeTelephonyClient()
    with TestClient(_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        session_id, token = _place(http, client)
        base = f"/telephony/exotel/status/{session_id}"
        report = {"CallSid": client.placed and "FAKECALL0001", "Status": "no-answer"}
        assert http.post(f"{base}/not-the-token", json=report).status_code == 403  # unsigned
        assert (
            http.post(f"/telephony/exotel/status/SESSION_X/{token}", json=report).status_code == 403
        )
        first = http.post(f"{base}/{token}", json=report).json()
        again = http.post(f"{base}/{token}", json=report).json()  # Exotel retries
        form = http.post(f"{base}/{token}", data={"CallSid": "FAKECALL0001", "Status": "no-answer"})
    assert (first["applied"], again["applied"], form.json()["applied"]) == (True, False, False)
    call = _session(committed, session_id)
    assert (call.status, call.outcome) == ("ENDED", "UNANSWERED")


def test_a_call_that_never_reached_us_fails_to_connect(test_settings, db_engine, committed):
    client = FakeTelephonyClient()
    with TestClient(_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        session_id, token = _place(http, client)
        http.post(f"/telephony/exotel/status/{session_id}/{token}", json={"Status": "failed"})
    assert _session(committed, session_id).outcome == "FAILED_TO_CONNECT"


def test_the_stream_refuses_a_wrong_token(test_settings, db_engine, committed):
    client = FakeTelephonyClient()
    with TestClient(_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        session_id, _token = _place(http, client)
        url = f"/telephony/exotel/stream/{session_id}/wrong"
        with pytest.raises(WebSocketDisconnect) as exc, http.websocket_connect(url) as ws:
            ws.receive_text()
    assert exc.value.code == 1008


def _start(rate="8000"):
    return {
        "event": "start",
        "sequence_number": "1",
        "stream_sid": "MZ1",
        "start": {
            "stream_sid": "MZ1",
            "call_sid": "FAKECALL0001",
            "account_sid": "acct",
            "from": "x",
            "to": "y",
            "custom_parameters": {},
            "media_format": {"encoding": "raw", "sample_rate": rate, "bit_rate": "128"},
        },
    }


def test_a_phone_call_is_greeted_and_a_hang_up_settles_it(test_settings, db_engine, committed):
    """End to end over the Exotel WebSocket: the greeting goes out as Exotel media, the caller
    hangs up mid-order, the order being built is cancelled and the call is recorded."""
    client = FakeTelephonyClient()
    llm = FakeLLM(
        [
            Reply("Namaste ji, main Marico se bol rahi hoon."),
            Reply("Ji, boliye."),
            ToolCalls(
                (
                    ToolCall(
                        id="c1",
                        name="update_order_draft",
                        arguments={"sku_id": "P001", "quantity": 10, "selling_unit": "piece"},
                    ),
                )
            ),
            Reply("Ji, das piece."),
        ]
    )
    with TestClient(_app(test_settings, db_engine, llm, client)) as http:
        session_id, token = _place(http, client)
        with http.websocket_connect(
            f"/telephony/exotel/stream/{session_id}/{token}?sample-rate=8000"
        ) as ws:
            ws.send_text(json.dumps({"event": "connected"}))
            ws.send_text(json.dumps(_start()))
            greeting = []
            while len(greeting) < 2:  # the greeting arrives as media chunks, each with a mark
                message = json.loads(ws.receive_text())
                assert message["stream_sid"] == "MZ1"
                greeting.append(message["event"])
            assert greeting == ["media", "mark"]
            # The text channel stands in for speech here: two retailer turns on the same call.
            turns = f"/api/v1/conversations/{session_id}/turns"
            http.post(turns, json={"utterance": "Haan ji, boliye"})
            http.post(turns, json={"utterance": "Parachute ke das"})
            ws.send_text(
                json.dumps(
                    {
                        "event": "stop",
                        "stream_sid": "MZ1",
                        "stop": {
                            "call_sid": "FAKECALL0001",
                            "account_sid": "acct",
                            "reason": "callended",
                        },
                    }
                )
            )
            # Like Exotel, wait for our side to finish the call and close the stream.
            with pytest.raises(WebSocketDisconnect):
                while True:
                    ws.receive_text()
        http.post(f"/telephony/exotel/status/{session_id}/{token}", json={"Status": "completed"})

    with committed() as s:
        call = s.get(CallSession, session_id)
        assert (call.status, call.outcome) == ("ENDED", "DISCONNECTED")
        (draft,) = s.scalars(select(OrderDraft).where(OrderDraft.call_session_id == session_id))
        assert (draft.status, draft.cancel_reason) == ("CANCELLED", "DISCONNECTED")
        statuses = set(
            s.scalars(select(TelephonyEvent.status).where(TelephonyEvent.session_id == session_id))
        )
        assert statuses == {"streaming", "completed"}
        transports = set(
            s.scalars(select(VoiceTurn.transport).where(VoiceTurn.session_id == session_id))
        )
        assert transports == {"EXOTEL"}


def test_the_page_can_follow_a_ringing_phone_and_hang_it_up(test_settings, db_engine, committed):
    client = FakeTelephonyClient()
    with TestClient(_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        session_id, token = _place(http, client)
        ringing = http.get(f"/api/v1/calls/phone/{session_id}").json()
        assert ringing == {
            "session_id": session_id,
            "provider_status": "queued",
            "status": "ACTIVE",
            "outcome": None,
            "connected": False,
        }
        hung = http.post(f"/api/v1/calls/phone/{session_id}/hangup").json()
        again = http.post(f"/api/v1/calls/phone/{session_id}/hangup").json()
        assert (hung["outcome"], again["outcome"]) == ("DISCONNECTED", None)
        assert http.get("/api/v1/calls/phone/SESSION_NONE").status_code == 404
        assert http.post("/api/v1/calls/phone/SESSION_NONE/hangup").status_code == 404


# --- Twilio (the demo provider, ADR-017 amendment) -----------------------------------------


def _twilio_app(test_settings, db_engine, llm, client):
    settings = test_settings.model_copy(
        update={
            "telephony_provider": "twilio",
            "twilio_sid": "SKkey",
            "twilio_client_secret": SecretStr("secret"),
            "twilio_account_sid": "ACacct",
            "twilio_auth_token": SecretStr("authtoken"),
            "twilio_from_number": "+15550000000",
            "public_base_url": "https://demo.example.org",
            "phone_test_numbers": {"R002": SecretStr("+910000000001")},
            "sarvam_api_key": SecretStr("sarvam"),
        }
    )
    app = create_app(
        settings,
        clock=at(18),
        engine=db_engine,
        llm=llm,
        telephony_client=client,
        turn_timeout_seconds=5.0,
    )
    app.state.speech = SpeechServices(stt=FakeSTT([]), tts=FakeTTS(seconds_per_char=0.001))
    return app


def _signed_post(http, path, fields, token="authtoken"):
    from app.telephony.client import twilio_signature

    signature = twilio_signature(token, "https://demo.example.org" + path, list(fields.items()))
    return http.post(path, data=fields, headers={"X-Twilio-Signature": signature})


def test_twilio_urls_and_channels(test_settings, db_engine, committed):
    client = FakeTelephonyClient()
    with TestClient(_twilio_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        assert http.get("/api/v1/calls/channels").json() == {
            "phone": True,
            "phone_retailers": ["R002"],
            "phone_provider": "twilio",
        }
        session_id, token = _place(http, client)
    placed = client.placed[-1]
    assert placed.caller_id == "+15550000000"
    assert placed.stream_url == (
        f"wss://demo.example.org/telephony/twilio/stream/{session_id}/{token}"
    )  # no query string: Twilio allows none
    assert placed.status_callback.endswith(f"/telephony/twilio/status/{session_id}/{token}")
    assert placed.instructions_url == (
        f"https://demo.example.org/telephony/twilio/twiml/{session_id}/{token}"
    )


def test_twilio_fetches_the_calls_instructions_with_the_call_token(
    test_settings, db_engine, committed
):
    """Live call, 2026-12-10: Twilio's instructions fetch arrived unsigned. The per-call token
    is what authenticates it. A wrong token is refused, and a present but invalid signature too."""
    client = FakeTelephonyClient()
    with TestClient(_twilio_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        session_id, token = _place(http, client)
        path = f"/telephony/twilio/twiml/{session_id}/{token}"
        fields = {"CallSid": "CA1", "AccountSid": "ACacct", "CallStatus": "in-progress"}
        wrong_token = http.post(f"/telephony/twilio/twiml/{session_id}/nope", data=fields)
        assert wrong_token.status_code == 403
        bad_signature = http.post(path, data=fields, headers={"X-Twilio-Signature": "AAAA"})
        assert bad_signature.status_code == 403
        unsigned = http.post(path, data=fields)
        assert unsigned.status_code == 200
        ok = _signed_post(http, path, fields)
    assert ok.status_code == 200 and unsigned.headers["content-type"].startswith("text/xml")
    assert unsigned.text == (
        "<Response><Connect><Stream url="
        f'"wss://demo.example.org/telephony/twilio/stream/{session_id}/{token}"/>'
        "</Connect></Response>"
    )


def test_twilio_status_needs_a_valid_signature_and_the_token(test_settings, db_engine, committed):
    client = FakeTelephonyClient()
    with TestClient(_twilio_app(test_settings, db_engine, FakeLLM([]), client)) as http:
        session_id, token = _place(http, client)
        path = f"/telephony/twilio/status/{session_id}/{token}"
        fields = {"CallSid": "CA1", "AccountSid": "ACacct", "CallStatus": "busy"}
        assert http.post(path, data=fields).status_code == 403  # unsigned
        forged = http.post(path, data=fields, headers={"X-Twilio-Signature": "AAAA"})
        assert forged.status_code == 403
        wrong_token = _signed_post(http, f"/telephony/twilio/status/{session_id}/x", fields)
        assert wrong_token.status_code == 403  # signed, but not our call's token
        first = _signed_post(http, path, fields).json()
        again = _signed_post(http, path, fields).json()
    assert (first["applied"], again["applied"]) == (True, False)
    call = _session(committed, session_id)
    assert (call.status, call.outcome) == ("ENDED", "UNANSWERED")


def test_a_twilio_phone_call_is_greeted_in_mulaw_and_settled_on_stop(
    test_settings, db_engine, committed
):
    client = FakeTelephonyClient()
    llm = FakeLLM([Reply("Namaste ji, main Marico se bol rahi hoon.")])
    with TestClient(_twilio_app(test_settings, db_engine, llm, client)) as http:
        session_id, token = _place(http, client)
        with http.websocket_connect(f"/telephony/twilio/stream/{session_id}/{token}") as ws:
            ws.send_text(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
            ws.send_text(
                json.dumps(
                    {
                        "event": "start",
                        "sequenceNumber": "1",
                        "streamSid": "MZ1",
                        "start": {
                            "streamSid": "MZ1",
                            "accountSid": "ACacct",
                            "callSid": "FAKECALL0001",
                            "tracks": ["inbound"],
                            "customParameters": {},
                            "mediaFormat": {
                                "encoding": "audio/x-mulaw",
                                "sampleRate": 8000,
                                "channels": 1,
                            },
                        },
                    }
                )
            )
            first = json.loads(ws.receive_text())
            assert first["event"] == "media" and first["streamSid"] == "MZ1"
            import base64

            assert len(base64.b64decode(first["media"]["payload"])) == 800  # 100 ms of µ-law
            ws.send_text(
                json.dumps(
                    {
                        "event": "stop",
                        "sequenceNumber": "9",
                        "streamSid": "MZ1",
                        "stop": {"accountSid": "ACacct", "callSid": "FAKECALL0001"},
                    }
                )
            )
            with pytest.raises(WebSocketDisconnect):
                while True:
                    ws.receive_text()
    with committed() as s:
        call = s.get(CallSession, session_id)
        assert (call.status, call.outcome) == ("ENDED", "DISCONNECTED")
        transports = set(
            s.scalars(select(VoiceTurn.transport).where(VoiceTurn.session_id == session_id))
        )
        assert transports == {"TWILIO"}
