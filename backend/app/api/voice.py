"""Browser voice calls over WebRTC (plan M11, ADR-017 amendment: Pipecat as transport only).

- `GET /voice/ice`: the ICE servers the browser should use (TURN from settings).
- `POST /voice/{session_id}/offer`: the browser's SDP offer for a live call session; returns
  the answer. The retailer is the call session's retailer; nothing in the request names them.
- `PATCH /voice/offer`: trickle ICE candidates.

When the browser connects, a VoiceSession serves the call in this process: BrowserTransport
-> Sarvam STT -> Agent Orchestrator -> Sarvam TTS -> BrowserTransport (ADR-010).
Mounted only where Pipecat is installed (`.[voice]`).
"""

import asyncio
import logging

from fastapi import APIRouter, Request
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)

from app.voice.browser import BrowserTransport
from app.voice.conversation import AgentConversation
from app.voice.gateway import VoiceSession
from app.voice.services import speech_services

log = logging.getLogger(__name__)
router = APIRouter(prefix="/voice", tags=["voice"])
CONNECT_TIMEOUT_S = 30


def _voice(state):
    """Per-app browser-call services, created on first use. Speech is shared with the phone."""
    if not hasattr(state, "voice"):
        speech = speech_services(state)  # VOICE_NOT_CONFIGURED without SARVAM_API_KEY
        state.voice = {
            "handler": SmallWebRTCRequestHandler(),
            "stt": speech.stt,
            "tts": speech.tts,
            "calls": set(),
        }
    return state.voice


@router.get("/ice")
def ice(request: Request) -> dict:
    settings = request.app.state.settings
    servers = []
    if settings.voice_turn_url:
        url = settings.voice_turn_url
        # UDP and TCP both: from Chrome to Docker Desktop's relay either path can stall while the
        # other works (M11 live calls, 2026-12-09); the browser uses whichever answers.
        urls = [url] if "transport=" in url else [url, f"{url}?transport=tcp"]
        servers.append(
            {
                "urls": urls,
                "username": settings.voice_turn_username,
                "credential": (
                    settings.voice_turn_password.get_secret_value()
                    if settings.voice_turn_password
                    else None
                ),
            }
        )
    return {"iceServers": servers, "relayOnly": settings.voice_relay_only and bool(servers)}


async def _serve(state, transport: BrowserTransport, conversation: AgentConversation) -> None:
    voice = state.voice
    await transport.start()
    try:
        await asyncio.wait_for(transport.connected.wait(), timeout=CONNECT_TIMEOUT_S)
    except TimeoutError:
        log.warning("voice_connect_timeout")
        await transport.close()
        return
    language = await asyncio.to_thread(conversation.starting_language)
    session = VoiceSession(
        transport,
        voice["stt"],
        voice["tts"],
        conversation,
        language=language,
        on_timing=conversation.record_timing,
    )
    try:
        await session.run()
    except Exception:
        log.exception("voice_call_failed")
        await transport.close()


@router.post("/{session_id}/offer")
async def offer(session_id: str, body: SmallWebRTCRequest, request: Request):
    state = request.app.state
    voice = _voice(state)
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
        transport_name="BROWSER",
    )
    # The call must be live before media is accepted (CALL_SESSION_NOT_FOUND, ALREADY_ENDED).
    await asyncio.to_thread(conversation.starting_language)

    async def on_connection(connection) -> None:
        task = asyncio.create_task(_serve(state, BrowserTransport(connection), conversation))
        voice["calls"].add(task)
        task.add_done_callback(voice["calls"].discard)

    return await voice["handler"].handle_web_request(
        request=body, webrtc_connection_callback=on_connection
    )


@router.patch("/offer")
async def candidates(body: SmallWebRTCPatchRequest, request: Request) -> dict:
    await _voice(request.app.state)["handler"].handle_patch_request(body)
    return {"status": "success"}
