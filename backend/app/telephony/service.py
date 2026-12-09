"""Telephony service (M13): placing a consented phone call, checking the provider's requests,
and recording its status reports once each.

Rules (docs/integrations/exotel.md, plan D-13, NFR-32):
- Only a retailer mapped to a consenting test number can be called; do-not-call is checked
  before that and is never overridable. Both happen before any request to the provider.
- Each call gets a random token. Exotel must present it on the audio stream and on every
  status report; only its hash is stored. Exotel does not sign webhooks, so this token is what
  makes an unauthenticated or replayed request fail.
- A status report is applied once per call and status: a repeat changes nothing.
Phone numbers and tokens are never logged or stored in clear.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.campaigns import service as campaigns
from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError
from app.core.ids import IdPrefix, new_id
from app.telephony.client import PlaceCall, TelephonyClient
from app.telephony.models import TelephonyCall, TelephonyEvent

# Terminal statuses of both providers (contract notes). busy / no-answer: never answered.
TERMINAL = frozenset({"completed", "failed", "busy", "no-answer", "canceled"})
NOT_ANSWERED = frozenset({"busy", "no-answer"})
STREAMING = "streaming"  # ours: the audio stream reached us, so a conversation began


@dataclass(frozen=True)
class PhoneCall:
    session_id: str
    retailer_id: str
    call_sid: str
    status: str


def twilio_credentials(settings: Settings) -> tuple[str, str, str] | None:
    """(username, password, account SID) for Twilio's REST API, or None if incomplete. An API
    key (SK...) pairs with its secret and needs TWILIO_ACCOUNT_SID; an Account SID (AC...)
    pairs with the Auth Token."""
    sid = settings.twilio_sid or ""
    if sid.startswith("SK") and settings.twilio_client_secret and settings.twilio_account_sid:
        return sid, settings.twilio_client_secret.get_secret_value(), settings.twilio_account_sid
    if sid.startswith("AC") and settings.twilio_auth_token:
        return sid, settings.twilio_auth_token.get_secret_value(), sid
    return None


def phone_enabled(settings: Settings) -> bool:
    if not settings.public_base_url:
        return False
    if settings.telephony_provider == "twilio":
        return bool(twilio_credentials(settings) and settings.twilio_from_number)
    return bool(
        settings.exotel_api_key
        and settings.exotel_api_token
        and settings.exotel_account_sid
        and settings.exotel_caller_id
    )


def _caller_id(settings: Settings) -> str:
    if settings.telephony_provider == "twilio":
        return settings.twilio_from_number
    return settings.exotel_caller_id


def callable_retailers(settings: Settings) -> list[str]:
    """Retailers with a consenting test number (IDs only: the numbers stay in settings)."""
    return sorted(settings.phone_test_numbers) if phone_enabled(settings) else []


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _urls(settings: Settings, session_id: str, token: str) -> tuple[str, str]:
    """The stream and status URLs given to the provider, each carrying the call's token."""
    base = (settings.public_base_url or "").rstrip("/")
    if not base.startswith("https://"):
        raise AppError(
            "TELEPHONY_NOT_CONFIGURED",
            "PUBLIC_BASE_URL must be an https:// address.",
            http_status=503,
        )
    provider = settings.telephony_provider
    stream = (
        f"wss://{base.removeprefix('https://')}/telephony/{provider}/stream/{session_id}/{token}"
    )
    if provider == "exotel":  # Twilio allows no query string on a stream URL
        stream += f"?sample-rate={settings.exotel_sample_rate}"
    return stream, f"{base}/telephony/{provider}/status/{session_id}/{token}"


def stream_url(settings: Settings, session_id: str, token: str) -> str:
    return _urls(settings, session_id, token)[0]


def twiml_url(settings: Settings, session_id: str, token: str) -> str:
    """Where Twilio fetches the call's instructions (`<Connect><Stream>` to `stream_url`)."""
    base = (settings.public_base_url or "").rstrip("/")
    return f"{base}/telephony/twilio/twiml/{session_id}/{token}"


def place_call(
    session: Session, clock: Clock, settings: Settings, client: TelephonyClient, retailer_id: str
) -> PhoneCall:
    """Call one retailer's consenting test phone. If the provider refuses, the caller's
    transaction rolls back: no call session is left behind."""
    if not phone_enabled(settings):
        raise AppError(
            "TELEPHONY_NOT_CONFIGURED",
            "Phone calls need the provider's settings and PUBLIC_BASE_URL.",
            http_status=503,
        )
    number = settings.phone_test_numbers.get(retailer_id)
    live = campaigns.start_operator_call(session, clock, retailer_id, channel="PHONE")  # DNC
    if number is None:
        raise AppError(
            "NOT_A_TEST_NUMBER",
            "Only retailers mapped to a consenting test number can be called (D-13).",
            http_status=403,
        )
    token = secrets.token_urlsafe(24)
    stream_url, status_url = _urls(settings, live.session_id, token)
    instructions = (
        twiml_url(settings, live.session_id, token)
        if settings.telephony_provider == "twilio"
        else None
    )
    call_sid = client.place_call(
        PlaceCall(
            to_number=number.get_secret_value(),
            caller_id=_caller_id(settings),
            stream_url=stream_url,
            status_callback=status_url,
            instructions_url=instructions,
        )
    )
    campaigns.set_provider_call_id(session, live.session_id, call_sid)
    now = clock.now()
    session.add(
        TelephonyCall(
            session_id=live.session_id,
            provider=settings.telephony_provider.upper(),
            call_sid=call_sid,
            token_hash=_hash(token),
            status="queued",
            created_at=now,
            updated_at=now,
        )
    )
    session.flush()
    return PhoneCall(live.session_id, retailer_id, call_sid, "queued")


def verify(session: Session, session_id: str, token: str) -> TelephonyCall:
    """The call if the token is the one issued for it; otherwise TELEPHONY_FORBIDDEN (403).
    The comparison takes the same time whatever the token."""
    call = session.get(TelephonyCall, session_id)
    expected = call.token_hash if call is not None else _hash(secrets.token_urlsafe(24))
    if call is None or not hmac.compare_digest(expected, _hash(token)):
        raise AppError("TELEPHONY_FORBIDDEN", "Not a call we placed.", http_status=403)
    return call


def record_status(session: Session, clock: Clock, call: TelephonyCall, status: str) -> bool:
    """Apply a status report once. Returns False for a repeat (nothing changes)."""
    status = status.strip().lower()[:24]
    seen = session.scalar(
        select(TelephonyEvent.event_id).where(
            TelephonyEvent.session_id == call.session_id, TelephonyEvent.status == status
        )
    )
    if seen is not None:
        return False
    now = clock.now()
    session.add(
        TelephonyEvent(
            event_id=new_id(IdPrefix.TELEPHONY_EVENT),
            session_id=call.session_id,
            status=status,
            received_at=now,
        )
    )
    call.status, call.updated_at = status, now
    session.flush()
    return True


def was_streamed(session: Session, session_id: str) -> bool:
    return (
        session.scalar(
            select(TelephonyEvent.event_id).where(
                TelephonyEvent.session_id == session_id, TelephonyEvent.status == STREAMING
            )
        )
        is not None
    )


def get_call(session: Session, session_id: str) -> TelephonyCall:
    call = session.get(TelephonyCall, session_id)
    if call is None:
        raise AppError("PHONE_CALL_NOT_FOUND", "No phone call with that ID.", http_status=404)
    return call
