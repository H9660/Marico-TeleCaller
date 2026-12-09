"""Exotel's side of a Voicebot stream, simulated from the contract note, for the shared gateway
tests (plan M13 acceptance: the M11 gateway suite passes unchanged against ExotelTransport).

The harness is the transport the gateway sees (it delegates to ExotelTransport over an
in-memory socket) and offers FakeTransport's test side, `say` and `hang_up`. Behind the socket
it plays Exotel as documented:
- `connected` then `start` (16 kHz here; the rate is a `start` field);
- the caller's audio as `media` events in 100 ms chunks;
- our `media` plays in real time; each `mark` is echoed once the audio before it has played;
- `clear` drops the audio not yet playing, and the marks behind it are never echoed;
- the caller hanging up sends `stop` with reason `callended`.
"""

import asyncio
import base64
import contextlib
import json
from collections import deque

from app.voice.audio import duration
from app.voice.exotel import ExotelTransport

RATE = 16000
CHUNK = 2 * RATE // 10  # 100 ms


class _Socket:
    """The WebSocket as ExotelTransport sees it; the harness is the other end."""

    def __init__(self, harness: "ExotelHarness") -> None:
        self._harness = harness
        self.inbound: asyncio.Queue[str | None] = asyncio.Queue()

    async def receive_text(self) -> str:
        message = await self.inbound.get()
        if message is None:
            raise ConnectionError("socket closed")
        return message

    async def send_text(self, text: str) -> None:
        self._harness.from_bot(json.loads(text))

    async def close(self) -> None:
        self._harness.closed = True
        self.inbound.put_nowait(None)


class ExotelHarness:
    def __init__(self) -> None:
        self.flushes = 0
        self.closed = False
        self.received_seconds = 0.0  # bot audio Exotel played to the caller
        self.cleared_events = 0
        self.stream_sid = "STREAM_TEST"
        self._socket = _Socket(self)
        self.inner = ExotelTransport(self._socket)
        self._queue: deque[tuple[str, object]] = deque()  # ("audio", seconds) | ("mark", name)
        self._wake = asyncio.Event()
        self._player: asyncio.Task | None = None

    def _send(self, message: dict) -> None:
        self._socket.inbound.put_nowait(json.dumps(message))

    async def start(self) -> None:
        self._send({"event": "connected"})
        self._send(
            {
                "event": "start",
                "sequence_number": "1",
                "stream_sid": self.stream_sid,
                "start": {
                    "stream_sid": self.stream_sid,
                    "call_sid": "CALL_TEST",
                    "account_sid": "ACCOUNT_TEST",
                    "from": "caller",
                    "to": "exophone",
                    "custom_parameters": {},
                    "media_format": {
                        "encoding": "raw",
                        "sample_rate": str(RATE),
                        "bit_rate": "256",
                    },
                },
            }
        )
        await self.inner.start(timeout=5)
        self._player = asyncio.create_task(self._play())

    # --- Exotel receiving from the bot ---
    def from_bot(self, message: dict) -> None:
        kind = message.get("event")
        assert message.get("stream_sid") == self.stream_sid, "every message names the stream"
        if kind == "media":
            pcm = base64.b64decode(message["media"]["payload"])
            assert len(pcm) % 320 == 0 and len(pcm) >= 2 * RATE // 10, "chunk rules"
            self._queue.append(("audio", duration(pcm, RATE)))
        elif kind == "mark":
            self._queue.append(("mark", message["mark"]["name"]))
        elif kind == "clear":
            self.cleared_events += 1
            self._queue.clear()  # what has not started playing is dropped
        self._wake.set()

    async def _play(self) -> None:
        while True:
            if not self._queue:
                self._wake.clear()
                await self._wake.wait()
                continue
            kind, value = self._queue.popleft()
            if kind == "audio":
                await asyncio.sleep(value)  # plays in real time
                self.received_seconds += value
            else:
                self._send(
                    {"event": "mark", "stream_sid": self.stream_sid, "mark": {"name": value}}
                )

    # --- the test side (as FakeTransport) ---
    async def say(self, pcm: bytes, chunk_ms: int = 20, *, paced: bool = False) -> None:
        for i in range(0, len(pcm), CHUNK):
            payload = base64.b64encode(pcm[i : i + CHUNK]).decode()
            self._send(
                {"event": "media", "stream_sid": self.stream_sid, "media": {"payload": payload}}
            )
            if paced:
                await asyncio.sleep(duration(pcm[i : i + CHUNK], RATE))

    async def hang_up(self) -> None:
        self._send(
            {
                "event": "stop",
                "stream_sid": self.stream_sid,
                "stop": {
                    "call_sid": "CALL_TEST",
                    "account_sid": "ACCOUNT_TEST",
                    "reason": "callended",
                },
            }
        )

    # --- the transport side: what the gateway calls ---
    @property
    def input_rate(self) -> int:
        return self.inner.input_rate

    @property
    def output_rate(self) -> int:
        return self.inner.output_rate

    def events(self):
        return self.inner.events()

    @property
    def sent(self) -> list[bytes]:
        return self.inner.sent

    async def send_audio(self, pcm: bytes) -> None:
        await self.inner.send_audio(pcm)

    async def flush(self) -> float:
        self.flushes += 1
        return await self.inner.flush()

    async def clear(self) -> None:
        await self.inner.clear()

    @property
    def clears(self) -> int:
        return self.inner.clears

    def played_seconds(self) -> float:
        return self.inner.played_seconds()

    async def close(self) -> None:
        await self.inner.close()
        if self._player is not None:
            self._player.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._player
