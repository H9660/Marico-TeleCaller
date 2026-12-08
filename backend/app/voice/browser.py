"""Browser transport: WebRTC through Pipecat's SmallWebRTC, as media transport only
(ADR-017 amendment, docs/integrations/webrtc.md).

A per-call Pipecat pipeline `transport.input() -> bridge -> transport.output()` runs in our
process. The bridge hands the retailer's PCM frames to the gateway; the gateway's audio goes
back as output frames; `clear` is Pipecat's interruption, which drops queued playback. No
Pipecat LLM, STT, TTS or agent feature is used.

Pipecat is an optional dependency (`pip install .[voice]`). It cannot load on the Windows dev
machine (Smart App Control), so this module is imported only where it is installed.
"""

import asyncio
import contextlib
import logging

from pipecat.frames.frames import (
    Frame,
    InputAudioRawFrame,
    InterruptionWorkerFrame,
    OutputAudioRawFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.transports.base_transport import TransportParams
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

from app.voice.audio import duration, silence
from app.voice.transport import AudioIn, Hangup, PlaybackClock, TransportEvent

log = logging.getLogger(__name__)

RATE = 16000  # Sarvam STT input and our TTS output rate: no conversion on the browser path
OUT_CHUNK_MS = 40  # Pipecat's default output chunk (audio_out_10ms_chunks=4)
PLAYOUT_LATENCY_S = 0.1  # network + browser jitter buffer, so "played" is never early


class _Bridge(FrameProcessor):
    """Passes every frame on; copies the retailer's audio to the gateway."""

    def __init__(self, inbound: asyncio.Queue) -> None:
        super().__init__()
        self._inbound = inbound

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            self._inbound.put_nowait(AudioIn(frame.audio))
        await self.push_frame(frame, direction)


class BrowserTransport:
    def __init__(self, connection, *, playout_latency: float = PLAYOUT_LATENCY_S) -> None:
        self.input_rate = RATE
        self.output_rate = RATE
        self._inbound: asyncio.Queue[TransportEvent] = asyncio.Queue()
        self._playback = PlaybackClock(latency=playout_latency)
        self._chunk = 2 * RATE * OUT_CHUNK_MS // 1000
        self._remainder = b""
        self.clears = 0
        self.sent: list[bytes] = []  # exactly what went to the browser, padding included
        transport = SmallWebRTCTransport(
            webrtc_connection=connection,
            params=TransportParams(
                audio_in_enabled=True,
                audio_out_enabled=True,
                audio_in_sample_rate=RATE,
                audio_out_sample_rate=RATE,
            ),
        )
        self._worker = PipelineWorker(
            Pipeline([transport.input(), _Bridge(self._inbound), transport.output()]),
            params=PipelineParams(audio_in_sample_rate=RATE, audio_out_sample_rate=RATE),
        )
        self._runner_task: asyncio.Task | None = None
        self.connected = asyncio.Event()

        @transport.event_handler("on_client_connected")
        async def _connected(_transport, _connection):
            self.connected.set()

        @transport.event_handler("on_client_disconnected")
        async def _disconnected(_transport, _connection):
            self._inbound.put_nowait(Hangup())

    async def start(self) -> None:
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(self._worker)
        self._runner_task = asyncio.create_task(runner.run())

    async def events(self):
        while True:
            event = await self._inbound.get()
            yield event
            if isinstance(event, Hangup):
                return

    async def _send(self, pcm: bytes) -> None:
        self.sent.append(pcm)
        self._playback.queued(duration(pcm, RATE))
        await self._worker.queue_frame(
            OutputAudioRawFrame(audio=pcm, sample_rate=RATE, num_channels=1)
        )

    async def send_audio(self, pcm: bytes) -> None:
        # Whole output chunks only: Pipecat keeps a partial chunk until more audio comes.
        data = self._remainder + pcm
        whole = len(data) - len(data) % self._chunk
        self._remainder = data[whole:]
        if whole:
            await self._send(data[:whole])

    async def flush(self) -> float:
        if not self._remainder:
            return 0.0
        padding = silence(OUT_CHUNK_MS / 1000, RATE)[: self._chunk - len(self._remainder)]
        data, self._remainder = self._remainder + padding, b""
        await self._send(data)
        return duration(padding, RATE)

    async def clear(self) -> None:
        self.clears += 1
        self._remainder = b""
        self._playback.cleared()
        await self._worker.queue_frame(InterruptionWorkerFrame())

    def played_seconds(self) -> float:
        return self._playback.played()

    async def close(self) -> None:
        with contextlib.suppress(Exception):
            await self._worker.cancel()
        if self._runner_task is not None:
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(self._runner_task, timeout=5)
