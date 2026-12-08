"""A real WebRTC call to BrowserTransport, for the shared gateway tests (plan M11 acceptance).

An aiortc peer plays the browser, as the voice page does: audio transceiver first, a data
channel with a ping every second, the SDP offer through Pipecat's request handler. The harness
is the transport the gateway sees (it delegates to BrowserTransport) and offers the same test
side as FakeTransport: `say` and `hang_up`. Needs Pipecat (Linux, Docker or CI).
"""

import asyncio
import contextlib
import fractions
import time
from collections import deque

RATE = 16000
FRAME = 320  # 20 ms at 16 kHz


class BrowserHarness:
    input_rate = RATE
    output_rate = RATE

    def __init__(self) -> None:
        self.flushes = 0
        self.closed = False
        self.received_seconds = 0.0  # agent audio that reached the "browser"
        self._outgoing: deque[bytes] = deque()
        self._tasks: list[asyncio.Task] = []

    async def start(self) -> None:
        import numpy as np
        from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription
        from av import AudioFrame
        from pipecat.transports.smallwebrtc.request_handler import (
            SmallWebRTCRequest,
            SmallWebRTCRequestHandler,
        )

        from app.voice.browser import BrowserTransport

        outgoing = self._outgoing

        class Microphone(MediaStreamTrack):
            kind = "audio"

            def __init__(self) -> None:
                super().__init__()
                self._samples = 0
                self._start: float | None = None

            async def recv(self):
                if self._start is None:
                    self._start = time.monotonic()
                wait = self._start + self._samples / RATE - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                chunk = outgoing.popleft() if outgoing else bytes(2 * FRAME)
                samples = np.frombuffer(chunk.ljust(2 * FRAME, b"\0"), dtype=np.int16)
                frame = AudioFrame.from_ndarray(samples[None, :], format="s16", layout="mono")
                frame.sample_rate = RATE
                frame.pts = self._samples
                frame.time_base = fractions.Fraction(1, RATE)
                self._samples += FRAME
                return frame

        self._pc = pc = RTCPeerConnection()
        pc.addTransceiver(Microphone(), direction="sendrecv")
        channel = pc.createDataChannel("app")

        async def ping():
            while True:
                if channel.readyState == "open":
                    channel.send(f"ping: {time.time()}")
                await asyncio.sleep(1)

        async def listen(track):
            with contextlib.suppress(Exception):
                while True:
                    frame = await track.recv()
                    self.received_seconds += frame.samples / frame.sample_rate

        @pc.on("track")
        def on_track(track):
            self._tasks.append(asyncio.create_task(listen(track)))

        self._tasks.append(asyncio.create_task(ping()))
        await pc.setLocalDescription(await pc.createOffer())
        created: list = []

        async def on_connection(connection):
            created.append(connection)

        handler = SmallWebRTCRequestHandler()
        answer = await handler.handle_web_request(
            request=SmallWebRTCRequest(sdp=pc.localDescription.sdp, type="offer"),
            webrtc_connection_callback=on_connection,
        )
        await pc.setRemoteDescription(RTCSessionDescription(sdp=answer["sdp"], type="answer"))
        self.inner = BrowserTransport(created[0])
        await self.inner.start()
        await asyncio.wait_for(self.inner.connected.wait(), timeout=15)

    # --- the test side (as FakeTransport) ---
    async def say(self, pcm: bytes, chunk_ms: int = 20, *, paced: bool = False) -> None:
        size = 2 * FRAME
        for i in range(0, len(pcm), size):
            self._outgoing.append(pcm[i : i + size])
        if paced:
            await asyncio.sleep(len(pcm) / (2 * RATE))

    async def hang_up(self) -> None:
        """The browser closes the call."""
        await self._pc.close()

    # --- the transport side: what the gateway calls ---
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
        self.closed = True
        await self.inner.close()
        for task in self._tasks:
            task.cancel()
        with contextlib.suppress(Exception):
            await self._pc.close()
