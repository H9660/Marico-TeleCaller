"""ExotelTransport against the contract note (M13): the start handshake, audio both ways,
marks, clear and the end of the stream. The socket is in memory; Exotel's messages are the
documented shapes (docs/integrations/exotel.md)."""

import asyncio
import base64
import json

import pytest

from app.voice.audio import tone
from app.voice.exotel import ExotelProtocolError, ExotelTransport
from app.voice.transport import AudioIn, Hangup


class Socket:
    def __init__(self, messages=()):
        self.inbound: asyncio.Queue = asyncio.Queue()
        for message in messages:
            self.inbound.put_nowait(json.dumps(message))
        self.out: list[dict] = []
        self.closed = False

    async def receive_text(self) -> str:
        message = await self.inbound.get()
        if message is None:
            raise ConnectionError("closed")
        return message

    async def send_text(self, text: str) -> None:
        self.out.append(json.loads(text))

    async def close(self) -> None:
        self.closed = True


def start_event(rate="8000", encoding="raw", sid="MZ123"):
    return {
        "event": "start",
        "sequence_number": "1",
        "stream_sid": sid,
        "start": {
            "stream_sid": sid,
            "call_sid": "CA1",
            "account_sid": "AC1",
            "from": "x",
            "to": "y",
            "custom_parameters": {"k": "v"},
            "media_format": {"encoding": encoding, "sample_rate": rate, "bit_rate": "128"},
        },
    }


def run(coro):
    return asyncio.run(coro)


def test_start_reads_the_rate_and_ids_from_exotel():
    async def main():
        transport = ExotelTransport(Socket([{"event": "connected"}, start_event("16000")]))
        await transport.start(timeout=1)
        return transport

    transport = run(main())
    assert (transport.input_rate, transport.output_rate) == (16000, 16000)
    assert (transport.stream_sid, transport.call_sid) == ("MZ123", "CA1")
    assert transport.custom_parameters == {"k": "v"}


@pytest.mark.parametrize(
    "messages",
    [
        [start_event(rate="11025")],  # a rate the contract does not list
        [start_event(encoding="mulaw")],  # not raw PCM
        [{"event": "stop", "stop": {"reason": "callended"}}],  # gone before it started
    ],
)
def test_a_stream_that_does_not_start_as_documented_is_refused(messages):
    with pytest.raises(ExotelProtocolError):
        run(ExotelTransport(Socket(messages)).start(timeout=1))


def test_no_start_in_time_is_refused():
    with pytest.raises(TimeoutError):
        run(ExotelTransport(Socket([{"event": "connected"}])).start(timeout=0.05))


def test_caller_audio_comes_in_and_stop_ends_the_stream():
    pcm = tone(0.1, 8000)

    async def main():
        socket = Socket(
            [
                start_event(),
                {
                    "event": "media",
                    "stream_sid": "MZ123",
                    "media": {
                        "chunk": "1",
                        "timestamp": "100",
                        "payload": base64.b64encode(pcm).decode(),
                    },
                },
                {"event": "dtmf", "stream_sid": "MZ123", "dtmf": {"digit": "5", "duration": "200"}},
                {
                    "event": "stop",
                    "stream_sid": "MZ123",
                    "stop": {"call_sid": "CA1", "account_sid": "AC1", "reason": "callended"},
                },
            ]
        )
        transport = ExotelTransport(socket)
        await transport.start(timeout=1)
        return [event async for event in transport.events()], transport

    events, transport = run(main())
    assert events == [AudioIn(pcm), Hangup("CALLENDED")] and transport.stop_reason == "callended"


def test_a_closed_socket_is_a_hang_up():
    async def main():
        socket = Socket([start_event()])
        transport = ExotelTransport(socket)
        await transport.start(timeout=1)
        socket.inbound.put_nowait(None)
        return [event async for event in transport.events()]

    assert run(main()) == [Hangup("SOCKET_CLOSED")]


def test_audio_goes_out_in_100_ms_chunks_with_a_mark_each_and_padding_on_flush():
    async def main():
        socket = Socket([start_event("8000")])
        transport = ExotelTransport(socket)
        await transport.start(timeout=1)
        await transport.send_audio(tone(0.25, 8000))  # 2.5 chunks
        padding = await transport.flush()
        return socket.out, padding

    out, padding = run(main())
    media = [m for m in out if m["event"] == "media"]
    marks = [m for m in out if m["event"] == "mark"]
    sizes = [len(base64.b64decode(m["media"]["payload"])) for m in media]
    assert sizes == [1600, 1600, 1600]  # 100 ms at 8 kHz, a multiple of 320 bytes
    assert padding == pytest.approx(0.05)
    assert [m["mark"]["name"] for m in marks] == ["0:0.100", "0:0.200", "0:0.300"]
    assert all(m["stream_sid"] == "MZ123" for m in out)


def test_playback_follows_echoed_marks_and_clear_drops_the_rest():
    async def main():
        socket = Socket([start_event("8000")])
        transport = ExotelTransport(socket)
        await transport.start(timeout=1)
        await transport.send_audio(tone(0.3, 8000))
        assert transport.played_seconds() == pytest.approx(0.0, abs=0.01)
        transport._on_mark("0:0.100")  # Exotel: the first chunk has played
        transport._on_mark("0:0.200")
        assert transport.played_seconds() == pytest.approx(0.2)
        await transport.clear()  # barge-in: the third chunk is dropped
        transport._on_mark("0:0.300")  # an echo for dropped audio would be ignored
        after_clear = transport.played_seconds()
        await transport.send_audio(tone(0.1, 8000))
        transport._on_mark("1:0.100")
        return socket.out, after_clear, transport.played_seconds()

    out, after_clear, later = run(main())
    assert {"event": "clear", "stream_sid": "MZ123"} in out
    assert after_clear == pytest.approx(0.2) and later == pytest.approx(0.3)


def test_without_any_mark_echo_playback_is_estimated_in_real_time():
    """If Exotel never echoed marks, the call must not stall waiting for them."""
    now = [100.0]

    async def main():
        socket = Socket([start_event("8000")])
        transport = ExotelTransport(socket, clock=lambda: now[0], playout_latency=0.0)
        await transport.start(timeout=1)
        await transport.send_audio(tone(0.2, 8000))
        now[0] += 0.15
        return transport.played_seconds()

    assert run(main()) == pytest.approx(0.15)


def test_close_is_idempotent_and_closes_the_socket():
    async def main():
        socket = Socket([start_event()])
        transport = ExotelTransport(socket)
        await transport.start(timeout=1)
        await transport.close()
        await transport.close()
        await transport.send_audio(tone(0.2, 8000))  # nothing is sent after close
        return socket

    socket = run(main())
    assert socket.closed and [m for m in socket.out if m["event"] == "media"] == []
