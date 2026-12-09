"""Twilio's side of a bidirectional Media Stream, simulated from the contract note, for the
shared gateway tests (plan M13: the M11 gateway suite passes unchanged on a phone transport).

As documented (docs/integrations/twilio.md):
- `connected` then `start`: `audio/x-mulaw`, 8000 Hz, one channel; camelCase fields;
- the caller's audio as µ-law `media` events (the test's 16 kHz audio is resampled to 8 kHz
  and µ-law encoded, as a phone line would carry it);
- our `media` plays in real time, in the order sent; each `mark` comes back once the audio
  before it has played;
- `clear` drops the audio not yet played and returns the pending marks at once;
- the caller hanging up sends `stop`.
"""

import asyncio
import base64

from app.voice.audio import duration, mulaw_to_pcm, pcm_to_mulaw, resample
from app.voice.twilio import TwilioTransport
from tests.voice.exotel_harness import ExotelHarness

TEST_RATE = 16000  # the gateway tests' audio
LINE_RATE = 8000
CHUNK = 2 * TEST_RATE // 50  # say() sends 20 ms of the test's audio per message


class TwilioHarness(ExotelHarness):
    def __init__(self) -> None:
        super().__init__()
        self.stream_sid = "MZTEST"
        self.inner = TwilioTransport(self._socket)

    async def start(self) -> None:
        self._send({"event": "connected", "protocol": "Call", "version": "1.0.0"})
        self._send(
            {
                "event": "start",
                "sequenceNumber": "1",
                "streamSid": self.stream_sid,
                "start": {
                    "streamSid": self.stream_sid,
                    "accountSid": "ACTEST",
                    "callSid": "CATEST",
                    "tracks": ["inbound"],
                    "customParameters": {},
                    "mediaFormat": {"encoding": "audio/x-mulaw", "sampleRate": 8000, "channels": 1},
                },
            }
        )
        await self.inner.start(timeout=5)
        self._player = asyncio.create_task(self._play())

    def from_bot(self, message: dict) -> None:
        kind = message.get("event")
        assert message.get("streamSid") == self.stream_sid, "every message names the stream"
        if kind == "media":
            mulaw = base64.b64decode(message["media"]["payload"])
            pcm = mulaw_to_pcm(mulaw)  # one µ-law byte per 8 kHz sample, no header
            self._queue.append(("audio", duration(pcm, LINE_RATE)))
        elif kind == "mark":
            self._queue.append(("mark", message["mark"]["name"]))
        elif kind == "clear":
            self.cleared_events += 1
            pending = [value for item, value in self._queue if item == "mark"]
            self._queue.clear()
            for name in pending:  # "any pending mark messages are returned to you"
                self._echo(name)
        self._wake.set()

    def _echo(self, name: str) -> None:
        self._send({"event": "mark", "streamSid": self.stream_sid, "mark": {"name": name}})

    async def _play(self) -> None:
        while True:
            if not self._queue:
                self._wake.clear()
                await self._wake.wait()
                continue
            kind, value = self._queue.popleft()
            if kind == "audio":
                await asyncio.sleep(value)
                self.received_seconds += value
            else:
                self._echo(value)

    async def say(self, pcm: bytes, chunk_ms: int = 20, *, paced: bool = False) -> None:
        for i in range(0, len(pcm), CHUNK):
            piece = pcm[i : i + CHUNK]
            payload = base64.b64encode(pcm_to_mulaw(resample(piece, TEST_RATE, LINE_RATE)))
            self._send(
                {
                    "event": "media",
                    "streamSid": self.stream_sid,
                    "media": {"track": "inbound", "payload": payload.decode()},
                }
            )
            if paced:
                await asyncio.sleep(duration(piece, TEST_RATE))

    async def hang_up(self) -> None:
        self._send(
            {
                "event": "stop",
                "streamSid": self.stream_sid,
                "stop": {"accountSid": "ACTEST", "callSid": "CATEST"},
            }
        )
