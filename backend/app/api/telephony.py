"""Phone calls through Twilio or Exotel (M13, ADR-017 amendment; contract notes
docs/integrations/twilio.md and exotel.md).

- `POST /api/v1/calls/phone`: call a retailer's consenting test phone (D-13).
- `GET /api/v1/calls/channels`: which channels this app can use, for the demo page.
- `WS /telephony/{twilio|exotel}/stream/{session_id}/{token}`: the provider's bidirectional
  audio stream. The same VoiceSession as the browser serves it; only the transport differs.
- `POST /telephony/{twilio|exotel}/status/{session_id}/{token}`: the provider's status report.
- `POST /telephony/twilio/twiml/{session_id}/{token}`: the call's instructions, which Twilio
  fetches when the call is answered.

Every provider request must carry the per-call token issued for that call (403 otherwise).
Twilio also signs its requests: with TWILIO_AUTH_TOKEN set, a Twilio status report must carry
a valid X-Twilio-Signature too. A repeated status report changes nothing. Phone numbers and
tokens are never logged.
"""

import asyncio
import json
import logging
from typing import Any
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request, Response, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from app.agent.orchestrator import end_on_disconnect
from app.campaigns import service as campaigns
from app.campaigns.schemas import CallOutcome
from app.core.errors import AppError
from app.telephony import service as telephony
from app.telephony.client import TwilioClient, twilio_signature_valid
from app.voice.conversation import AgentConversation
from app.voice.exotel import ExotelTransport
from app.voice.gateway import VoiceSession
from app.voice.media_stream import MediaStreamError, MediaStreamTransport
from app.voice.services import speech_services
from app.voice.twilio import TwilioTransport

log = logging.getLogger(__name__)
api = APIRouter(prefix="/calls", tags=["calls"])
exotel_routes = APIRouter(prefix="/telephony/exotel", tags=["telephony"], include_in_schema=False)
twilio_routes = APIRouter(prefix="/telephony/twilio", tags=["telephony"], include_in_schema=False)


class PhoneCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retailer_id: str = Field(pattern=r"^R\d{3}$")


class PhoneCallResponse(BaseModel):
    session_id: str
    retailer_id: str
    status: str


@api.get("/channels")
def channels(request: Request) -> dict[str, Any]:
    """What the demo page may offer. Phone needs the provider's settings, a public address, Sarvam
    and at least one consenting test number; only the retailer IDs are shown, never numbers."""
    settings = request.app.state.settings
    retailers = telephony.callable_retailers(settings)
    return {
        "phone": bool(retailers) and settings.sarvam_api_key is not None,
        "phone_retailers": retailers,
        "phone_provider": settings.telephony_provider if retailers else None,
    }


@api.post("/phone", response_model=PhoneCallResponse, status_code=201)
def place_phone_call(body: PhoneCallRequest, request: Request) -> PhoneCallResponse:
    state = request.app.state
    if state.telephony_client is None:
        raise AppError(
            "TELEPHONY_NOT_CONFIGURED",
            "Phone calls need the provider's settings and PUBLIC_BASE_URL.",
            http_status=503,
        )
    with state.session_factory() as session, session.begin():
        call = telephony.place_call(
            session, state.clock, state.settings, state.telephony_client, body.retailer_id
        )
    return PhoneCallResponse(
        session_id=call.session_id, retailer_id=call.retailer_id, status="ACTIVE"
    )


@api.get("/phone/{session_id}")
def phone_call_status(session_id: str, request: Request) -> dict[str, Any]:
    """What the demo page shows while the phone rings: the provider's status and the call's."""
    with request.app.state.session_factory() as session:
        call = telephony.get_call(session, session_id)
        live = campaigns.get_session(session, session_id)
        return {
            "session_id": session_id,
            "provider_status": call.status,
            "status": live.status,
            "outcome": live.outcome,
            "connected": telephony.was_streamed(session, session_id),
        }


@api.post("/phone/{session_id}/hangup")
async def hang_up_phone(session_id: str, request: Request) -> dict[str, Any]:
    """The operator ends a phone call: our side of the stream closes, which ends the call (to
    be confirmed live, contract note), and the conversation is settled like a disconnect."""
    state = request.app.state
    transport = _streams(state).get(session_id)
    if transport is not None:
        await transport.close()

    def settle() -> str | None:
        with state.session_factory() as session, session.begin():
            telephony.get_call(session, session_id)  # PHONE_CALL_NOT_FOUND
            return end_on_disconnect(session, state.clock, session_id)

    return {"session_id": session_id, "outcome": await asyncio.to_thread(settle)}


def _streams(state) -> dict[str, MediaStreamTransport]:
    """Live phone streams by call session, so the operator can hang one up."""
    if not hasattr(state, "phone_streams"):
        state.phone_streams = {}
    return state.phone_streams


async def _serve_stream(
    websocket: WebSocket, session_id: str, token: str, transport: MediaStreamTransport, name: str
) -> None:
    state = websocket.app.state

    def check() -> None:
        with state.session_factory() as session:
            telephony.verify(session, session_id, token)

    def streaming() -> None:  # the call was answered and its audio reached us
        with state.session_factory() as session, session.begin():
            call = telephony.verify(session, session_id, token)
            telephony.record_status(session, state.clock, call, telephony.STREAMING)

    try:
        await asyncio.to_thread(check)
        speech = speech_services(state)
    except AppError as exc:
        log.warning("telephony_stream_refused", extra={"code": exc.code})
        await websocket.close(code=1008)
        return
    await websocket.accept()
    conversation = AgentConversation(
        session_factory=state.session_factory,
        clock=state.clock,
        llm=state.llm,
        adapter=state.order_adapter,
        session_id=session_id,
        timeout_seconds=state.turn_timeout_seconds,
        store_transcript=state.store_transcript,
        classify=state.language_classifier,
        language_follows_model=state.language_follows_model,
        transport_name=name,
    )
    try:
        await transport.start()
        await asyncio.to_thread(streaming)
        language = await asyncio.to_thread(conversation.starting_language)
    except (MediaStreamError, TimeoutError, AppError, ValueError) as exc:
        log.warning("telephony_stream_not_started", extra={"error": type(exc).__name__})
        await transport.close()
        await conversation.disconnected()
        return
    session = VoiceSession(
        transport,
        speech.stt,
        speech.tts,
        conversation,
        language=language,
        on_timing=conversation.record_timing,
    )
    _streams(state)[session_id] = transport
    try:
        await session.run()
    except Exception:
        log.exception("telephony_call_failed")
        await transport.close()
    finally:
        _streams(state).pop(session_id, None)


@exotel_routes.websocket("/stream/{session_id}/{token}")
async def exotel_stream(websocket: WebSocket, session_id: str, token: str) -> None:
    await _serve_stream(websocket, session_id, token, ExotelTransport(websocket), "EXOTEL")


@twilio_routes.websocket("/stream/{session_id}/{token}")
async def twilio_stream(websocket: WebSocket, session_id: str, token: str) -> None:
    await _serve_stream(websocket, session_id, token, TwilioTransport(websocket), "TWILIO")


async def _json_or_form(request: Request) -> list[tuple[str, str]]:
    """The report's fields as (name, value) pairs, from JSON or a form (either provider)."""
    if "json" in request.headers.get("content-type", ""):
        try:
            body = await request.json()
        except (ValueError, json.JSONDecodeError):
            return []
        return [(str(k), str(v)) for k, v in body.items()] if isinstance(body, dict) else []
    form = await request.form()
    return [(key, str(value)) for key, value in form.multi_items()]


async def _apply_status(request: Request, session_id: str, token: str, status: str) -> dict:
    state = request.app.state
    status = status.strip().lower()

    def apply() -> bool:
        with state.session_factory() as session, session.begin():
            call = telephony.verify(session, session_id, token)  # 403 without our token
            if not status or not telephony.record_status(session, state.clock, call, status):
                return False  # nothing to apply, or a repeat
            if status not in telephony.TERMINAL:
                return True
            if telephony.was_streamed(session, session_id):
                # A conversation took place: settle it like any disconnect (a no-op when the
                # gateway already did, or the agent ended the call).
                end_on_disconnect(session, state.clock, session_id)
            elif status in telephony.NOT_ANSWERED:
                campaigns.end_unanswered(session, state.clock, session_id, CallOutcome.UNANSWERED)
            else:  # failed, canceled, or answered but the audio never reached us
                campaigns.end_unanswered(
                    session, state.clock, session_id, CallOutcome.FAILED_TO_CONNECT
                )
            return True

    applied = await asyncio.to_thread(apply)
    return {"ok": True, "applied": applied}  # 200 for a valid call (contract notes)


@exotel_routes.post("/status/{session_id}/{token}")
async def exotel_status(session_id: str, token: str, request: Request) -> dict[str, Any]:
    fields = dict(await _json_or_form(request))
    return await _apply_status(request, session_id, token, fields.get("Status", ""))


async def _twilio_fields(request: Request) -> list[tuple[str, str]]:
    """The form exactly as Twilio encoded it: the raw body, decoded by the standard library
    with blank values kept. No framework handling sits between Twilio's signature and us."""
    body = (await request.body()).decode("utf-8", errors="replace")
    return parse_qsl(body, keep_blank_values=True)


def _check_twilio_signature(
    request: Request, fields: list[tuple[str, str]], *, required: bool = True
) -> None:
    """With TWILIO_AUTH_TOKEN set, a request that carries Twilio's signature must match the exact
    URL it was given (our public address plus this path) and its form fields. A request with
    no signature is refused only when `required`: Twilio's instructions fetch arrived unsigned
    on the first live call (2026-12-10), so that path relies on the per-call token instead."""
    settings = request.app.state.settings
    if settings.twilio_auth_token is None:
        return
    if not required and not request.headers.get("X-Twilio-Signature"):
        return
    url = (settings.public_base_url or "").rstrip("/") + request.url.path
    if request.url.query:
        url += "?" + request.url.query
    secret = settings.twilio_auth_token.get_secret_value()
    signature = request.headers.get("X-Twilio-Signature")
    if not twilio_signature_valid(secret, url, fields, signature):
        # Names and shapes only, never values: enough to see what Twilio signed differently.
        log.warning(
            "twilio_signature_invalid",
            extra={
                "endpoint": request.url.path.split("/")[3],
                "has_signature": bool(signature),
                "field_names": sorted(name for name, _ in fields),
                "query_present": bool(request.url.query),
                "content_type": request.headers.get("content-type", ""),
            },
        )
        raise AppError("TELEPHONY_FORBIDDEN", "Not a valid Twilio request.", http_status=403)


@twilio_routes.post("/twiml/{session_id}/{token}")
async def twilio_twiml(session_id: str, token: str, request: Request) -> Response:
    """Twilio fetches the call's instructions when the call is answered: connect its audio to
    our WebSocket. A trial account refuses inline TwiML, hence this URL (contract note)."""
    state = request.app.state
    fields = await _twilio_fields(request)
    _check_twilio_signature(request, fields, required=False)  # the token is checked below

    def check() -> None:
        with state.session_factory() as session:
            telephony.verify(session, session_id, token)  # 403 without our token

    await asyncio.to_thread(check)
    stream = telephony.stream_url(state.settings, session_id, token)
    return Response(content=TwilioClient.twiml(stream), media_type="text/xml")


@twilio_routes.post("/status/{session_id}/{token}")
async def twilio_status(session_id: str, token: str, request: Request) -> dict[str, Any]:
    fields = await _twilio_fields(request)
    _check_twilio_signature(request, fields)
    return await _apply_status(request, session_id, token, dict(fields).get("CallStatus", ""))
