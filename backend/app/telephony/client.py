"""Phone provider REST clients (M13): Exotel and Twilio place an outbound call that streams
its audio to our WebSocket.

Written from the contract note (docs/integrations/exotel.md): `POST /v1/Accounts/<sid>/Calls/
connect` with HTTP Basic auth, form-encoded, `StreamUrl` + `StreamType=bidirectional`. Nothing
here logs the keys, the phone numbers or the URLs (they carry a per-call token).
"""

import base64
import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Protocol
from xml.sax.saxutils import quoteattr

import httpx

from app.core.errors import AppError

REQUEST_TIMEOUT_S = 15.0


@dataclass(frozen=True)
class PlaceCall:
    to_number: str  # the retailer's (consenting test) phone
    caller_id: str  # our ExoPhone / Twilio number
    stream_url: str  # wss://..., with the per-call token
    status_callback: str  # https://..., with the per-call token
    instructions_url: str | None = None  # Twilio: where it fetches the call's TwiML
    time_limit_s: int = 900


class TelephonyClient(Protocol):
    def place_call(self, call: PlaceCall) -> str:
        """Returns the provider's call ID. Raises AppError TELEPHONY_UNAVAILABLE / _REJECTED."""
        ...


class ExotelClient:
    def __init__(
        self,
        *,
        api_key: str,
        api_token: str,
        account_sid: str,
        subdomain: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._auth = (api_key, api_token)
        self._url = f"https://{subdomain}/v1/Accounts/{account_sid}/Calls/connect.json"
        self._transport = transport

    def place_call(self, call: PlaceCall) -> str:
        form = {
            "From": call.to_number,
            "CallerId": call.caller_id,
            "StreamUrl": call.stream_url,
            "StreamType": "bidirectional",
            "CallType": "trans",
            "TimeLimit": str(call.time_limit_s),
            "StatusCallback": call.status_callback,
            "StatusCallbackContentType": "application/json",
        }
        try:
            with httpx.Client(
                auth=self._auth, timeout=REQUEST_TIMEOUT_S, transport=self._transport
            ) as client:
                response = client.post(self._url, data=form)
        except httpx.HTTPError as exc:
            raise AppError(
                "TELEPHONY_UNAVAILABLE",
                "The phone service did not respond.",
                http_status=503,
                retryable=True,
            ) from exc
        if response.status_code >= 400:
            # The error body is Exotel's message; only its status is kept (no numbers leak).
            raise AppError(
                "TELEPHONY_REJECTED",
                f"The phone service refused the call (HTTP {response.status_code}).",
                http_status=502,
                retryable=response.status_code == 429 or response.status_code >= 500,
                details={"provider_status": response.status_code},
            )
        body = response.json()
        call_obj = body.get("Call") or body.get("call") or {}
        sid = call_obj.get("Sid") or call_obj.get("sid")
        if not sid:
            raise AppError(
                "TELEPHONY_REJECTED", "The phone service gave no call ID.", http_status=502
            )
        return sid


@dataclass
class FakeTelephonyClient:
    """Records calls instead of placing them; tests set `fail` to inject an error."""

    placed: list[PlaceCall] = field(default_factory=list)
    fail: AppError | None = None

    def place_call(self, call: PlaceCall) -> str:
        if self.fail is not None:
            raise self.fail
        self.placed.append(call)
        return f"FAKECALL{len(self.placed):04d}"


# --- Twilio (docs/integrations/twilio.md) -----------------------------------------------------

TWILIO_API = "https://api.twilio.com/2010-04-01"


class TwilioClient:
    """`POST /Accounts/{AccountSid}/Calls.json`. Twilio fetches the call's TwiML from our
    `Url` (`<Connect><Stream>` to our WebSocket, bidirectional). Auth is HTTP Basic with an
    API key SID and secret, or the Account SID and Auth Token.

    Only `To`, `From`, `Url` and `StatusCallback` are sent. On the first live call
    (2026-12-10) a trial account refused inline `Twiml` and `StatusCallbackMethod` ("trial
    accounts have limited parameter access"); `Url` was accepted. Without
    `StatusCallbackEvent`, Twilio sends the `completed` callback, which carries the terminal
    status: all the backend needs."""

    def __init__(
        self,
        *,
        username: str,
        password: str,
        account_sid: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._auth = (username, password)
        self._url = f"{TWILIO_API}/Accounts/{account_sid}/Calls.json"
        self._transport = transport

    @staticmethod
    def twiml(stream_url: str) -> str:
        # No query string on a <Stream> URL (contract note): the token is in the path.
        return f"<Response><Connect><Stream url={quoteattr(stream_url)}/></Connect></Response>"

    def place_call(self, call: PlaceCall) -> str:
        if not call.instructions_url:
            raise AppError(
                "TELEPHONY_NOT_CONFIGURED",
                "A Twilio call needs its instructions URL.",
                http_status=503,
            )
        form = {
            "To": call.to_number,
            "From": call.caller_id,
            "Url": call.instructions_url,
            "StatusCallback": call.status_callback,
        }
        try:
            with httpx.Client(
                auth=self._auth, timeout=REQUEST_TIMEOUT_S, transport=self._transport
            ) as client:
                response = client.post(self._url, data=form)
        except httpx.HTTPError as exc:
            raise AppError(
                "TELEPHONY_UNAVAILABLE",
                "The phone service did not respond.",
                http_status=503,
                retryable=True,
            ) from exc
        if response.status_code >= 400:
            raise AppError(  # Twilio's body is not kept: it may echo the numbers
                "TELEPHONY_REJECTED",
                f"The phone service refused the call (HTTP {response.status_code}).",
                http_status=502,
                retryable=response.status_code == 429 or response.status_code >= 500,
                details={"provider_status": response.status_code},
            )
        sid = response.json().get("sid")
        if not sid:
            raise AppError(
                "TELEPHONY_REJECTED", "The phone service gave no call ID.", http_status=502
            )
        return sid


def twilio_signature(auth_token: str, url: str, params: list[tuple[str, str]]) -> str:
    """X-Twilio-Signature for a form POST: HMAC-SHA1, keyed with the Auth Token, of the full
    URL followed by every parameter's name and value, sorted by name, with no delimiters;
    base64 (Twilio's security docs)."""
    data = url + "".join(name + value for name, value in sorted(params))
    digest = hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def twilio_signature_valid(
    auth_token: str, url: str, params: list[tuple[str, str]], signature: str | None
) -> bool:
    if not signature:
        return False
    return hmac.compare_digest(twilio_signature(auth_token, url, params), signature)
