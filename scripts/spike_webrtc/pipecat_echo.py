"""Spike S4 (plan M0, D-16): Pipecat SmallWebRTC as a browser media transport.

Throwaway code, kept out of backend/. One FastAPI process serves the page, takes the WebRTC
offer and runs a minimal Pipecat pipeline per connection:

    transport.input() -> Echo -> transport.output()

- Echo sends the retailer's audio straight back (round-trip latency).
- App message {"type": "play", "seconds": N} queues an N-second test tone (playback).
- App message {"type": "stop"} interrupts: queued audio is dropped (barge-in stop latency).
- App message {"type": "echo", "on": bool} switches the echo.

Contract and measurements: docs/integrations/webrtc.md. It does not run natively on the Windows
dev machine (Smart App Control blocks aiortc's SRTP binding), so run it in Docker with the
local TURN relay:
    cd scripts/spike_webrtc && docker compose -p s4 up -d --build
    open http://localhost:7860/?turn=turn:localhost:3478&user=s4&pass=s4&beeps=30&stops=10
    ("Run measured test" needs no microphone; "Talk" echoes your microphone)
    docker compose -p s4 down
Server-side echo timing: GET /onsets. Output chunk size: OUT_CHUNKS (default 4).
"""

import argparse
import asyncio
import math
import os
import struct
import time
from pathlib import Path

import uvicorn
from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import FileResponse
from loguru import logger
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
from pipecat.transports.smallwebrtc import transport as smallwebrtc_transport
from pipecat.transports.smallwebrtc.request_handler import (
    SmallWebRTCPatchRequest,
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from pipecat.transports.smallwebrtc.transport import SmallWebRTCTransport
from pipecat.workers.runner import WorkerRunner

RATE = 16000  # the STT input rate (Sarvam, S2); output at the same rate for the echo
CHUNK_MS = 20
HERE = Path(__file__).parent

app = FastAPI()
handler = SmallWebRTCRequestHandler()

# Server-side split of the echo round trip: when a beep onset arrives in the input, and when
# it leaves the output track. Spike instrumentation only.
ONSET_RMS = 1500  # int16 RMS; the beep is ~0.8 full scale, silence ~0
onsets = {"in": [], "out": []}


def _rms(pcm: bytes) -> float:
    count = len(pcm) // 2
    values = struct.unpack(f"<{count}h", pcm[: count * 2])
    return math.sqrt(sum(v * v for v in values) / max(count, 1))


class _Edge:
    def __init__(self, name: str) -> None:
        self.name, self.loud = name, False

    def feed(self, pcm: bytes) -> None:
        loud = _rms(pcm) > ONSET_RMS
        if loud and not self.loud:
            onsets[self.name].append(time.perf_counter())
        self.loud = loud


_out_edge = _Edge("out")
_original_recv = smallwebrtc_transport.RawAudioTrack.recv


async def _recv_with_onsets(self):
    frame = await _original_recv(self)
    _out_edge.feed(frame.to_ndarray().tobytes())
    return frame


smallwebrtc_transport.RawAudioTrack.recv = _recv_with_onsets


class Echo(FrameProcessor):
    """Turns input audio into output audio while echo is on. Every frame is passed on."""

    def __init__(self) -> None:
        super().__init__()
        self.on = True
        self.edge = _Edge("in")

    async def process_frame(self, frame: Frame, direction: FrameDirection) -> None:
        await super().process_frame(frame, direction)
        if isinstance(frame, InputAudioRawFrame):
            self.edge.feed(frame.audio)
        if self.on and isinstance(frame, InputAudioRawFrame):
            await self.push_frame(
                OutputAudioRawFrame(
                    audio=frame.audio, sample_rate=frame.sample_rate, num_channels=1
                )
            )
        await self.push_frame(frame, direction)


def tone(seconds: float, hz: float = 440.0) -> list[OutputAudioRawFrame]:
    samples = RATE * CHUNK_MS // 1000
    frames = []
    for c in range(int(seconds * 1000 / CHUNK_MS)):
        pcm = b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * hz * (c * samples + i) / RATE)))
            for i in range(samples)
        )
        frames.append(OutputAudioRawFrame(audio=pcm, sample_rate=RATE, num_channels=1))
    return frames


async def run_bot(connection) -> None:
    transport = SmallWebRTCTransport(
        webrtc_connection=connection,
        params=TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=RATE,
            audio_out_sample_rate=RATE,
            audio_out_10ms_chunks=int(os.environ.get("OUT_CHUNKS", "4")),  # Pipecat default 4
        ),
    )
    echo = Echo()
    worker = PipelineWorker(
        Pipeline([transport.input(), echo, transport.output()]),
        params=PipelineParams(audio_in_sample_rate=RATE, audio_out_sample_rate=RATE),
    )

    @transport.event_handler("on_client_connected")
    async def on_connected(_transport, _connection):
        logger.info("client connected")

    @transport.event_handler("on_client_disconnected")
    async def on_disconnected(_transport, _connection):
        logger.info("client disconnected")
        await worker.cancel()

    @transport.event_handler("on_app_message")
    async def on_message(_transport, message, _sender):
        kind = message.get("type") if isinstance(message, dict) else None
        if kind == "play":
            await worker.queue_frames(tone(float(message.get("seconds", 5))))
        elif kind == "stop":
            started = time.perf_counter()
            await worker.queue_frame(InterruptionWorkerFrame())
            logger.info(f"interruption queued in {(time.perf_counter() - started) * 1000:.1f} ms")
        elif kind == "echo":
            echo.on = bool(message.get("on"))

    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    await runner.run()


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(HERE / "client.html")


@app.post("/api/offer")
async def offer(request: SmallWebRTCRequest, background_tasks: BackgroundTasks):
    async def on_connection(connection):
        background_tasks.add_task(run_bot, connection)

    return await handler.handle_web_request(
        request=request, webrtc_connection_callback=on_connection
    )


@app.patch("/api/offer")
async def candidates(request: SmallWebRTCPatchRequest):
    await handler.handle_patch_request(request)
    return {"status": "success"}


@app.get("/onsets")
async def onset_report():
    """Server time from each input beep onset to the next output onset (echo only)."""
    delays, j = [], 0
    for t_in in onsets["in"]:
        while j < len(onsets["out"]) and onsets["out"][j] < t_in:
            j += 1
        if j < len(onsets["out"]) and onsets["out"][j] - t_in < 1.0:
            delays.append(round((onsets["out"][j] - t_in) * 1000, 1))
    return {"in": len(onsets["in"]), "out": len(onsets["out"]), "server_ms": delays}


@app.post("/onsets/reset")
async def onset_reset():
    onsets["in"].clear(), onsets["out"].clear()
    return {"ok": True}


@app.get("/healthz")
async def healthz():
    return {"status": "ok", "loop": type(asyncio.get_running_loop()).__name__}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7860)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)
