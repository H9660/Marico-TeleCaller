"""The transport boundary of the Voice Gateway (ADR-017, plan §5.1).

A transport turns its wire format into the same internal events and back:
- in: `AudioIn` (PCM16 mono at `input_rate`) and `Hangup`;
- out: `send_audio` (queued for playback at `output_rate`), `clear` (drop everything queued,
  for barge-in) and `close`.

It also reports `played_seconds()`: how much audio has actually been played out since the call
started, excluding audio that was cleared. The gateway uses it to know what the retailer heard
(ADR-013). `flush()` marks the end of a reply, so a transport that sends fixed-size chunks can
send its remainder. Nothing downstream of the gateway knows which transport is in use.
"""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Protocol

from app.voice.audio import duration


@dataclass(frozen=True)
class AudioIn:
    pcm: bytes


@dataclass(frozen=True)
class Hangup:
    reason: str = "REMOTE"


TransportEvent = AudioIn | Hangup


class Transport(Protocol):
    input_rate: int
    output_rate: int

    def events(self) -> AsyncIterator[TransportEvent]: ...

    async def send_audio(self, pcm: bytes) -> None: ...

    async def flush(self) -> float:
        """End of a reply. Returns the seconds of silence added to fill the last chunk (0.0 if
        none). That padding plays after the speech, so the gateway waits for it too."""
        ...

    async def clear(self) -> None: ...

    def played_seconds(self) -> float: ...

    async def close(self) -> None: ...


class PlaybackClock:
    """Real-time playback model: queued audio plays from the moment the queue was idle, at one
    second per second, starting `latency` seconds late (network and jitter buffer). It never
    reports audio as played before it can have been heard."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic, latency: float = 0.0):
        self._clock = clock
        self._latency = latency
        self._played = 0.0  # seconds played and settled (before the current run)
        self._run_start: float | None = None  # when the current run of queued audio started
        self._run_queued = 0.0  # seconds queued in the current run

    def _in_run(self) -> float:
        elapsed = self._clock() - self._run_start - self._latency
        return max(0.0, min(elapsed, self._run_queued))

    def _settle(self) -> None:
        if self._run_start is not None and self._in_run() >= self._run_queued:
            self._played += self._run_queued
            self._run_start, self._run_queued = None, 0.0

    def queued(self, seconds: float) -> None:
        self._settle()
        if self._run_start is None:
            self._run_start = self._clock()
        self._run_queued += seconds

    def cleared(self) -> None:
        if self._run_start is not None:
            self._played += self._in_run()
        self._run_start, self._run_queued = None, 0.0

    def played(self) -> float:
        self._settle()
        return self._played + (self._in_run() if self._run_start is not None else 0.0)


class FakeTransport:
    """In-memory transport for tests. Playback runs in real time from the first queued byte,
    like a speaker, using an injectable monotonic clock."""

    def __init__(
        self,
        *,
        input_rate: int = 16000,
        output_rate: int = 16000,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.input_rate = input_rate
        self.output_rate = output_rate
        self._inbound: asyncio.Queue[TransportEvent] = asyncio.Queue()
        self._playback = PlaybackClock(clock=clock)
        self.sent: list[bytes] = []
        self.flushes = 0
        self.clears = 0
        self.closed = False

    # --- test side ---
    async def say(self, pcm: bytes, chunk_ms: int = 20, *, paced: bool = False) -> None:
        """Feed retailer audio in 20 ms chunks; `paced` feeds them in real time, like a mic."""
        size = 2 * self.input_rate * chunk_ms // 1000
        start = time.monotonic()
        for n, i in enumerate(range(0, len(pcm), size), start=1):
            await self._inbound.put(AudioIn(pcm[i : i + size]))
            if paced:  # against an absolute schedule: coarse OS timers must not slow it down
                await asyncio.sleep(max(0.0, start + n * chunk_ms / 1000 - time.monotonic()))

    async def hang_up(self) -> None:
        await self._inbound.put(Hangup())

    # --- transport side ---
    async def events(self) -> AsyncIterator[TransportEvent]:
        while True:
            event = await self._inbound.get()
            yield event
            if isinstance(event, Hangup):
                return

    async def send_audio(self, pcm: bytes) -> None:
        self.sent.append(pcm)
        self._playback.queued(duration(pcm, self.output_rate))

    async def flush(self) -> float:
        self.flushes += 1
        return 0.0

    async def clear(self) -> None:
        self.clears += 1
        self._playback.cleared()

    def played_seconds(self) -> float:
        return self._playback.played()

    async def close(self) -> None:
        self.closed = True
