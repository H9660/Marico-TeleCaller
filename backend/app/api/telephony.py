"""Phone calls through Exotel (M13, ADR-014; contract note docs/integrations/exotel.md).

- `POST /api/v1/calls/phone`: call a retailer's consenting test phone (D-13).
- `GET /api/v1/calls/channels`: which channels this app can use, for the demo page.
- `WS /telephony/exotel/stream/{session_id}/{token}`: Exotel's bidirectional audio stream.
  The same VoiceSession as the browser serves it; only the transport differs.
- `POST /telephony/exotel/status/{session_id}/{token}`: Exotel's status report for the call.

Exotel does not sign its requests, so the per-call token in both paths is the check: a request
without the token issued for that call is refused (403), and a repeated status report changes
nothing. Phone numbers and tokens are never logged.
"""

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Request, WebSocket
from pydantic import BaseModel, ConfigDict, Field

from app.agent.orchestrator import end_on_disconnect
from app.campaigns import service as campaigns
from app.campaigns.schemas import CallOutcome
from app.core.errors import AppError
from app.telephony import service as telephony
from app.voice.conversation import AgentConversation
from app.voice.exotel import ExotelProtocolError, ExotelTransport
from app.voice.gateway import VoiceSession
from app.voice.services import speech_services

log = logging.getLogger(__name__)
api = APIRouter(prefix="/calls", tags=["calls"])
provider = APIRouter(prefix="/telephony/exotel", tags=["telephony"], include_in_schema=False)


class PhoneCallRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retailer_id: str = Field(pattern=r"^R\d{3}$")


class PhoneCallResponse(BaseModel):
    session_id: str
    retailer_id: str
    status: str


@api.get("/channels")
def channels(request: Request) -> dict[str, Any]:
    """What the demo page may offer. Phone needs Exotel settings, a public address, Sarvam
    and at least one consenting test number; only the retailer IDs are shown, never numbers."""
    settings = request.app.state.settings
    retailers = telephony.callable_retailers(settings)
    return {
        "phone": bool(retailers) and settings.sarvam_api_key is not None,
        "phone_retailers": retailers,
    }


@api.post("/phone", response_model=PhoneCallResponse, status_code=201)
def place_phone_call(body: PhoneCallRequest, request: Request) -> PhoneCallResponse:
    state = request.app.state
    if state.telephony_client is None:
        raise AppError(
            "TELEPHONY_NOT_CONFIGURED",
            "Phone calls need the Exotel settings and PUBLIC_BASE_URL.",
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


def _streams(state) -> dict[str, ExotelTransport]:
    """Live phone streams by call session, so the operator can hang one up."""
    if not hasattr(state, "phone_streams"):
        state.phone_streams = {}
    return state.phone_streams


@provider.websocket("/stream/{session_id}/{token}")
async def exotel_stream(websocket: WebSocket, session_id: str, token: str) -> None:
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
    transport = ExotelTransport(websocket)
    conversation = AgentConversation(
        session_factory=state.session_factory,
        clock=state.clock,
        llm=state.llm,
        adapter=state.order_adapter,
        session_id=session_id,
        timeout_seconds=state.turn_timeout_seconds,
        store_transcript=state.store_transcript,
        classify=state.language_classifier,
        transport_name="EXOTEL",
    )
    try:
        await transport.start()
        await asyncio.to_thread(streaming)
        language = await asyncio.to_thread(conversation.starting_language)
    except (ExotelProtocolError, TimeoutError, AppError, ValueError) as exc:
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


async def _report(request: Request) -> dict[str, Any]:
    """Exotel sends JSON when asked (we ask), else multipart or urlencoded form."""
    if "json" in request.headers.get("content-type", ""):
        try:
            body = await request.json()
        except (ValueError, json.JSONDecodeError):
            return {}
        return body if isinstance(body, dict) else {}
    form = await request.form()
    return {key: form.get(key) for key in form}


@provider.post("/status/{session_id}/{token}")
async def exotel_status(session_id: str, token: str, request: Request) -> dict[str, Any]:
    state = request.app.state
    report = await _report(request)
    status = str(report.get("Status") or report.get("CallStatus") or "").strip().lower()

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
    return {"ok": True, "applied": applied}  # always 200 for a valid call (contract note)
