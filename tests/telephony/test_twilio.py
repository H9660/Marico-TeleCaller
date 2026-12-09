"""Twilio client, signatures and provider selection (M13, docs/integrations/twilio.md)."""

import base64
import hashlib
import hmac

import httpx
import pytest
from pydantic import SecretStr

from app.core.errors import AppError
from app.telephony import service as telephony
from app.telephony.client import (
    PlaceCall,
    TwilioClient,
    twilio_signature,
    twilio_signature_valid,
)

CALL = PlaceCall(
    to_number="+910000000001",
    caller_id="+15550000000",
    stream_url="wss://demo.example.org/telephony/twilio/stream/S1/T1",
    status_callback="https://demo.example.org/telephony/twilio/status/S1/T1",
    instructions_url="https://demo.example.org/telephony/twilio/twiml/S1/T1",
)


def _client(handler):
    return TwilioClient(
        username="SKkey",
        password="secret",
        account_sid="ACacct",
        transport=httpx.MockTransport(handler),
    )


def test_the_call_is_placed_with_only_the_parameters_a_trial_account_accepts():
    """Live call, 2026-12-10: a trial account refused inline Twiml and StatusCallbackMethod
    ("trial accounts have limited parameter access") and accepted Url + StatusCallback."""
    seen = {}

    def handler(request):
        seen["request"] = request
        return httpx.Response(201, json={"sid": "CA" + "0" * 32, "status": "queued"})

    assert _client(handler).place_call(CALL) == "CA" + "0" * 32
    request = seen["request"]
    assert str(request.url) == "https://api.twilio.com/2010-04-01/Accounts/ACacct/Calls.json"
    assert request.headers["authorization"] == "Basic " + base64.b64encode(b"SKkey:secret").decode()
    form = dict(httpx.QueryParams(request.content.decode()))
    assert form == {
        "To": "+910000000001",
        "From": "+15550000000",
        "Url": "https://demo.example.org/telephony/twilio/twiml/S1/T1",
        "StatusCallback": "https://demo.example.org/telephony/twilio/status/S1/T1",
    }


def test_a_twilio_call_needs_its_instructions_url():
    from dataclasses import replace

    with pytest.raises(AppError) as exc:
        _client(lambda r: httpx.Response(201, json={"sid": "CA1"})).place_call(
            replace(CALL, instructions_url=None)
        )
    assert exc.value.code == "TELEPHONY_NOT_CONFIGURED"


def test_the_twiml_connects_the_call_to_our_stream():
    assert TwilioClient.twiml(CALL.stream_url) == (
        '<Response><Connect><Stream url="wss://demo.example.org/telephony/twilio/stream/S1/T1"/>'
        "</Connect></Response>"
    )


def test_twiml_escapes_the_url():
    assert TwilioClient.twiml('wss://x/"a"&b') == (
        "<Response><Connect><Stream url='wss://x/\"a\"&amp;b'/></Connect></Response>"
    )


@pytest.mark.parametrize(("status", "retryable"), [(401, False), (429, True), (500, True)])
def test_a_refusal_keeps_only_the_status(status, retryable):
    client = _client(lambda r: httpx.Response(status, json={"message": "+910000000001 invalid"}))
    with pytest.raises(AppError) as exc:
        client.place_call(CALL)
    assert exc.value.code == "TELEPHONY_REJECTED" and exc.value.retryable is retryable
    assert "+91" not in exc.value.message


def test_the_signature_follows_twilios_algorithm():
    url = "https://demo.example.org/telephony/twilio/status/S1/T1"
    params = [("To", "+15550000000"), ("CallStatus", "completed"), ("CallSid", "CA1")]
    data = url + "CallSidCA1" + "CallStatuscompleted" + "To+15550000000"  # sorted, no delimiters
    expected = base64.b64encode(hmac.new(b"token", data.encode(), hashlib.sha1).digest()).decode()
    assert twilio_signature("token", url, params) == expected
    assert twilio_signature_valid("token", url, list(reversed(params)), expected)  # order-free
    assert not twilio_signature_valid("token", url + "x", params, expected)  # other URL
    assert not twilio_signature_valid("token", url, params + [("x", "1")], expected)  # tampered
    assert not twilio_signature_valid("other", url, params, expected)  # other account
    assert not twilio_signature_valid("token", url, params, None)


@pytest.mark.parametrize(
    ("values", "enabled"),
    [
        (
            {
                "twilio_sid": "SKk",
                "twilio_client_secret": SecretStr("s"),
                "twilio_account_sid": "ACa",
            },
            True,
        ),
        ({"twilio_sid": "SKk", "twilio_client_secret": SecretStr("s")}, False),  # no AC...
        ({"twilio_sid": "ACa", "twilio_auth_token": SecretStr("t")}, True),
        ({"twilio_sid": "ACa"}, False),
    ],
)
def test_twilio_needs_a_complete_credential_pair(test_settings, values, enabled):
    settings = test_settings.model_copy(
        update={
            "telephony_provider": "twilio",
            "twilio_from_number": "+15550000000",
            "public_base_url": "https://demo.example.org",
            **values,
        }
    )
    assert telephony.phone_enabled(settings) is enabled
