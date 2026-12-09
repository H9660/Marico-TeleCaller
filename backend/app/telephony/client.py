"""Exotel REST client: places an outbound call that streams to our WebSocket (M13).

Written from the contract note (docs/integrations/exotel.md): `POST /v1/Accounts/<sid>/Calls/
connect` with HTTP Basic auth, form-encoded, `StreamUrl` + `StreamType=bidirectional`. Nothing
here logs the keys, the phone numbers or the URLs (they carry a per-call token).
"""

from dataclasses import dataclass, field
from typing import Protocol

import httpx

from app.core.errors import AppError

REQUEST_TIMEOUT_S = 15.0


@dataclass(frozen=True)
class PlaceCall:
    to_number: str  # the retailer's (consenting test) phone: Exotel's `From`, called first
    caller_id: str  # our ExoPhone
    stream_url: str  # wss://..., with the per-call token
    status_callback: str  # https://..., with the per-call token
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
