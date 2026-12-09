"""Provider media streams as a Voice Gateway transport (M13): the part Exotel's Voicebot
stream and Twilio's bidirectional Media Stream have in common.

Both providers open a WebSocket to us and speak JSON with the same events:
- in: `connected`, `start` (stream and call IDs, audio format), `media` (base64 audio), `mark`
  (audio we sent before that mark has finished playing), `dtmf`, `stop`;
- out: `media`, `mark`, `clear` (drop the audio not yet played: barge-in).
They differ in field names and audio encoding, which subclasses supply (`_read_start`,
`_encode`, `_decode`, `SID_KEY`, `RATES`); see docs/integrations/exotel.md and twilio.md.

Audio goes out in 100 ms chunks, each followed by a mark. The provider echoes the marks as
playback reaches them, which gives the playback position the gateway uses to know what the
retailer heard (ADR-013). Until a first mark comes back, a real-time estimate stands in, so a
provider that never echoes marks cannot stall a call. Nothing here logs audio, numbers or IDs.
"""

import asyncio
import base64
import contextlib
import json
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

from app.voice.audio import duration, silence
from app.voice.transport import AudioIn, Hangup, PlaybackClock, TransportEvent

CHUNK_MS = 100
PLAYOUT_LATENCY_S = 0.3  # network and phone-side buffer, for the estimate before marks arrive
START_TIMEOUT_S = 10.0


class MediaStreamError(Exception):
    """The stream did not begin as the provider's contract says (no `start`, wrong format)."""


class MediaStreamTransport:
    def __init__(
        self,
        websocket: Any,  # Starlette WebSocket, or anything with receive_text/send_text/close
        *,
        clock: Callable[[], float] = time.monotonic,
        playout_latency: float = PLAYOUT_LATENCY_S,
    ) -> None:
        self._ws = websocket
        self.input_rate = self.output_rate = 8000
        self.stream_sid: str | None = None
        self.call_sid: str | None = None
        self.custom_parameters: dict[str, Any] = {}
        self._estimate = PlaybackClock(clock=clock, latency=playout_latency)
        self._chunk = 0
        self._remainder = b""
        # Playback position from marks: seconds settled before the current run of audio (runs
        # are separated by `clear`), plus the latest mark echoed within the current run.
        self._epoch = 0
        self._sent_in_run = 0.0
        self._marked_in_run = 0.0
        self._settled = 0.0
        self._marks_seen = False
        self._closed = False
        self.sent: list[bytes] = []  # every chunk sent, padding included (tests)
        self.clears = 0
        self.stop_reason: str | None = None

    # --- setup ---
    async def start(self, timeout: float = START_TIMEOUT_S) -> None:
        """Read until the `start` event; set the call IDs and the audio rate from it."""

        async def wait_for_start() -> dict:
            while True:
                message = json.loads(await self._ws.receive_text())
                if message.get("event") == "start":
                    return message
                if message.get("event") == "stop":
                    raise MediaStreamError("the stream stopped before it started")

        message = await asyncio.wait_for(wait_for_start(), timeout)
        self.stream_sid, self.call_sid, self.custom_parameters, rate = self._read_start(message)
        if rate not in self.RATES or not self.stream_sid:
            raise MediaStreamError("unsupported sample rate or no stream")
        self.input_rate = self.output_rate = rate
        self._chunk = 2 * rate * CHUNK_MS // 1000  # PCM16 bytes per chunk, before encoding

    # --- provider hooks ---
    SID_KEY = "stream_sid"  # the stream ID field in messages we send
    RATES: frozenset[int] = frozenset({8000})

    def _read_start(self, message: dict) -> tuple[str | None, str | None, dict, int]:
        raise NotImplementedError

    def _decode(self, payload: bytes) -> bytes:
        return payload  # provider audio to PCM16

    def _encode(self, pcm: bytes) -> bytes:
        return pcm  # PCM16 to provider audio

    # --- in ---
    async def events(self) -> AsyncIterator[TransportEvent]:
        while True:
            try:
                raw = await self._ws.receive_text()
            except Exception:  # the socket closed: the call is over for us
                yield Hangup("SOCKET_CLOSED")
                return
            try:
                message = json.loads(raw)
            except ValueError:
                continue
            kind = message.get("event")
            if kind == "media":
                payload = (message.get("media") or {}).get("payload")
                if payload:
                    yield AudioIn(self._decode(base64.b64decode(payload)))
            elif kind == "mark":
                self._on_mark(str((message.get("mark") or {}).get("name", "")))
            elif kind == "stop":
                self.stop_reason = str((message.get("stop") or {}).get("reason", "stopped"))
                yield Hangup(self.stop_reason.upper())
                return

    def _on_mark(self, name: str) -> None:
        epoch, _, at = name.partition(":")
        try:
            epoch_no, seconds = int(epoch), float(at)
        except ValueError:
            return
        if epoch_no == self._epoch:  # marks of audio dropped by `clear` are ignored
            self._marks_seen = True
            self._marked_in_run = max(self._marked_in_run, seconds)

    # --- out ---
    async def _send(self, message: dict) -> None:
        if not self._closed:
            await self._ws.send_text(json.dumps(message))

    async def _send_chunk(self, pcm: bytes) -> None:
        self.sent.append(pcm)
        seconds = duration(pcm, self.output_rate)
        self._sent_in_run += seconds
        self._estimate.queued(seconds)
        payload = base64.b64encode(self._encode(pcm)).decode()
        await self._send(
            {"event": "media", self.SID_KEY: self.stream_sid, "media": {"payload": payload}}
        )
        name = f"{self._epoch}:{self._sent_in_run:.3f}"
        await self._send({"event": "mark", self.SID_KEY: self.stream_sid, "mark": {"name": name}})

    async def send_audio(self, pcm: bytes) -> None:
        data = self._remainder + pcm
        whole = len(data) - len(data) % self._chunk
        self._remainder = data[whole:]
        for i in range(0, whole, self._chunk):
            await self._send_chunk(data[i : i + self._chunk])

    async def flush(self) -> float:
        if not self._remainder:
            return 0.0
        padding = silence(CHUNK_MS / 1000, self.output_rate)[: self._chunk - len(self._remainder)]
        data, self._remainder = self._remainder + padding, b""
        await self._send_chunk(data)
        return duration(padding, self.output_rate)

    async def clear(self) -> None:
        self.clears += 1
        # The run moves on before `clear` goes out: marks the provider returns for audio it
        # drops (Twilio returns them at once) then belong to an old run and are ignored.
        self._settled = self.played_seconds()
        self._estimate.cleared()
        self._epoch += 1
        self._sent_in_run = self._marked_in_run = 0.0
        self._remainder = b""
        await self._send({"event": "clear", self.SID_KEY: self.stream_sid})

    def played_seconds(self) -> float:
        if self._marks_seen:
            return self._settled + self._marked_in_run
        return self._estimate.played()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            await self._ws.close()
