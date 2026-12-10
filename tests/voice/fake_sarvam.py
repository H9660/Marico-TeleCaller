"""A local stand-in for Sarvam's STT and TTS WebSockets, following the contract note
(docs/integrations/sarvam.md) message for message. It records what the adapters send.

STT: after `speech_frames` audio frames it sends `vad.speech_start`; after `final_frames` it
sends `vad.speech_end` and `transcript.final` with the next scripted text.
TTS: after a `config`, each `text` + `flush` gets `chunks` audio messages of silence and a
`final` event. A text containing "FAIL" gets an in-band error instead.
"""

import asyncio
import base64
import json
from http import HTTPStatus
from urllib.parse import parse_qs, urlparse

from websockets.asyncio.server import serve

KEY = "test-key"


class FakeSarvam:
    def __init__(
        self,
        transcripts=(),
        *,
        speech_frames=2,
        final_frames=5,
        chunks=2,
        chunk_ms=50,
        detected=("hi-IN", 1.0),
    ):
        self.transcripts = list(transcripts)
        # With language_code=auto, finals carry the detected language (documented; LIVE).
        self.detected = list(detected) if isinstance(detected, list) else [detected]
        self.speech_frames = speech_frames
        self.final_frames = final_frames
        self.chunks = chunks
        self.chunk_ms = chunk_ms
        self.stt_connections: list[dict] = []  # query of each STT connection
        self.stt_frames: list[list[bytes]] = []  # audio per STT connection
        self.stt_messages: list[list[dict]] = []
        self.tts_connections: list[dict] = []
        self.tts_messages: list[list[dict]] = []
        self.rejected = 0
        self._server = None
        self.port = None

    @property
    def stt_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/speech-to-text-realtime/ws"

    @property
    def tts_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/text-to-speech/ws"

    async def __aenter__(self):
        self._server = await serve(self._handle, "127.0.0.1", 0, process_request=self._check)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc):
        self._server.close()
        await self._server.wait_closed()

    def _check(self, connection, request):
        if request.headers.get("api-subscription-key") != KEY:
            self.rejected += 1
            return connection.respond(HTTPStatus.FORBIDDEN, "invalid key\n")
        return None

    async def _handle(self, ws):
        url = urlparse(ws.request.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path.startswith("/speech-to-text"):
            await self._stt(ws, query)
        else:
            await self._tts(ws, query)

    async def _stt(self, ws, query):
        self.stt_connections.append(query)
        frames: list[bytes] = []
        messages: list[dict] = []
        self.stt_frames.append(frames)
        self.stt_messages.append(messages)
        await ws.send(json.dumps({"event": "session.begin", "request_id": "r1"}))
        count = 0
        async for raw in ws:
            message = json.loads(raw)
            messages.append(message)
            if message.get("event") == "end":
                break
            if message.get("event") != "audio_input":
                continue
            frames.append(base64.b64decode(message["audio"]))
            count += 1
            if count == self.speech_frames:
                await ws.send(json.dumps({"event": "vad.speech_start", "utterance_idx": 0}))
            if count == self.final_frames:
                await ws.send(json.dumps({"event": "vad.speech_end", "utterance_idx": 0}))
                text = self.transcripts.pop(0) if self.transcripts else ""
                final = {"event": "transcript.final", "utterance_idx": 0, "text": text}
                if query.get("language_code") == "auto":
                    code, confidence = (
                        self.detected.pop(0) if len(self.detected) > 1 else (self.detected[0])
                    )
                    final |= {"language": code, "language_confidence": confidence}
                await ws.send(json.dumps(final))
                count = 0

    async def _tts(self, ws, query):
        self.tts_connections.append(query)
        messages: list[dict] = []
        self.tts_messages.append(messages)
        rate = 16000
        pending = ""
        async for raw in ws:
            message = json.loads(raw)
            messages.append(message)
            if message["type"] == "config":
                rate = message["data"]["speech_sample_rate"]
            elif message["type"] == "text":
                pending += message["data"]["text"]
            elif message["type"] == "flush":
                if "FAIL" in pending:
                    await ws.send(
                        json.dumps({"type": "error", "data": {"message": "bad", "code": 422}})
                    )
                else:
                    chunk = bytes(2 * rate * self.chunk_ms // 1000)
                    for _ in range(self.chunks):
                        await asyncio.sleep(0)
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "audio",
                                    "data": {
                                        "content_type": "audio/pcm",
                                        "audio": base64.b64encode(chunk).decode(),
                                    },
                                }
                            )
                        )
                    await ws.send(json.dumps({"type": "event", "data": {"event_type": "final"}}))
                pending = ""
