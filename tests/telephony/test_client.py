"""ExotelClient's request against the contract note (M13): nothing leaves the test."""

import httpx
import pytest

from app.core.errors import AppError
from app.telephony.client import ExotelClient, PlaceCall

CALL = PlaceCall(
    to_number="+910000000001",
    caller_id="08000000000",
    stream_url="wss://demo.example.org/telephony/exotel/stream/S/T?sample-rate=8000",
    status_callback="https://demo.example.org/telephony/exotel/status/S/T",
)


def _client(handler):
    return ExotelClient(
        api_key="key",
        api_token="token",
        account_sid="acct",
        subdomain="api.in.exotel.com",
        transport=httpx.MockTransport(handler),
    )


def test_the_call_is_placed_as_the_contract_note_says():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["request"] = request
        return httpx.Response(200, json={"Call": {"Sid": "CA123", "Status": "queued"}})

    assert _client(handler).place_call(CALL) == "CA123"
    request = seen["request"]
    assert request.method == "POST"
    assert str(request.url) == "https://api.in.exotel.com/v1/Accounts/acct/Calls/connect.json"
    assert request.headers["authorization"] == "Basic a2V5OnRva2Vu"  # key:token
    form = dict(httpx.QueryParams(request.content.decode()))
    assert form == {
        "From": "+910000000001",
        "CallerId": "08000000000",
        "StreamUrl": CALL.stream_url,
        "StreamType": "bidirectional",
        "CallType": "trans",
        "TimeLimit": "900",
        "StatusCallback": CALL.status_callback,
        "StatusCallbackContentType": "application/json",
    }


@pytest.mark.parametrize(
    ("status", "retryable"), [(401, False), (403, False), (429, True), (503, True)]
)
def test_a_refusal_is_reported_without_the_providers_message(status, retryable):
    client = _client(
        lambda r: httpx.Response(status, json={"RestException": {"Message": "+91..."}})
    )
    with pytest.raises(AppError) as exc:
        client.place_call(CALL)
    assert exc.value.code == "TELEPHONY_REJECTED" and exc.value.retryable is retryable
    assert "+91" not in exc.value.message and exc.value.details == {"provider_status": status}


def test_an_unreachable_provider_is_retryable():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(AppError) as exc:
        _client(handler).place_call(CALL)
    assert (exc.value.code, exc.value.retryable) == ("TELEPHONY_UNAVAILABLE", True)


def test_a_response_without_a_call_id_is_a_refusal():
    with pytest.raises(AppError) as exc:
        _client(lambda r: httpx.Response(200, json={"Call": {}})).place_call(CALL)
    assert exc.value.code == "TELEPHONY_REJECTED"
