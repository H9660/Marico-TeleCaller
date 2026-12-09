"""TwilioTransport and µ-law against the contract note (M13, docs/integrations/twilio.md)."""

import asyncio
import base64
import warnings

import pytest

from app.voice.audio import mulaw_to_pcm, pcm_to_mulaw, tone
from app.voice.media_stream import MediaStreamError
from app.voice.transport import AudioIn, Hangup
from app.voice.twilio import TwilioTransport
from tests.voice.test_exotel_transport import Socket


def start_event(encoding="audio/x-mulaw", rate=8000, channels=1):
    return {
        "event": "start",
        "sequenceNumber": "1",
        "streamSid": "MZ1",
        "start": {
            "streamSid": "MZ1",
            "accountSid": "AC1",
            "callSid": "CA1",
            "tracks": ["inbound"],
            "customParameters": {"a": "b"},
            "mediaFormat": {"encoding": encoding, "sampleRate": rate, "channels": channels},
        },
    }


def test_mulaw_matches_the_itu_reference_on_every_sample():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        audioop = pytest.importorskip("audioop")  # removed in Python 3.13
    from array import array

    pcm = array("h", range(-32768, 32768)).tobytes()
    assert pcm_to_mulaw(pcm) == audioop.lin2ulaw(pcm, 2)
    assert mulaw_to_pcm(bytes(range(256))) == audioop.ulaw2lin(bytes(range(256)), 2)


def test_mulaw_round_trip_keeps_speech_close():
    pcm = tone(0.05, 8000, amplitude=8000)
    back = mulaw_to_pcm(pcm_to_mulaw(pcm))
    assert len(back) == len(pcm) and len(pcm_to_mulaw(pcm)) == len(pcm) // 2
    from array import array

    a, b = array("h", pcm), array("h", back)
    assert max(abs(x - y) for x, y in zip(a, b, strict=True)) < 300  # µ-law step at this level


def test_start_reads_twilios_camel_case_fields():
    async def main():
        transport = TwilioTransport(
            Socket([{"event": "connected", "protocol": "Call"}, start_event()])
        )
        await transport.start(timeout=1)
        return transport

    transport = asyncio.run(main())
    assert (transport.stream_sid, transport.call_sid, transport.input_rate) == ("MZ1", "CA1", 8000)
    assert transport.custom_parameters == {"a": "b"}


@pytest.mark.parametrize(
    "event", [start_event(encoding="audio/l16"), start_event(rate=16000), start_event(channels=2)]
)
def test_anything_but_mono_mulaw_at_8_khz_is_refused(event):
    with pytest.raises(MediaStreamError):
        asyncio.run(TwilioTransport(Socket([event])).start(timeout=1))


def test_caller_audio_is_decoded_from_mulaw_and_stop_hangs_up():
    pcm = tone(0.02, 8000)
    mulaw = pcm_to_mulaw(pcm)

    async def main():
        socket = Socket(
            [
                start_event(),
                {
                    "event": "media",
                    "sequenceNumber": "2",
                    "streamSid": "MZ1",
                    "media": {
                        "track": "inbound",
                        "chunk": "1",
                        "timestamp": "5",
                        "payload": base64.b64encode(mulaw).decode(),
                    },
                },
                {
                    "event": "stop",
                    "sequenceNumber": "3",
                    "streamSid": "MZ1",
                    "stop": {"accountSid": "AC1", "callSid": "CA1"},
                },
            ]
        )
        transport = TwilioTransport(socket)
        await transport.start(timeout=1)
        return [event async for event in transport.events()]

    assert asyncio.run(main()) == [AudioIn(mulaw_to_pcm(mulaw)), Hangup("STOPPED")]


def test_audio_goes_out_as_mulaw_in_100_ms_chunks_named_by_stream_sid():
    async def main():
        socket = Socket([start_event()])
        transport = TwilioTransport(socket)
        await transport.start(timeout=1)
        await transport.send_audio(tone(0.2, 8000))
        return socket.out

    out = asyncio.run(main())
    media = [m for m in out if m["event"] == "media"]
    assert [len(base64.b64decode(m["media"]["payload"])) for m in media] == [800, 800]
    assert all(m["streamSid"] == "MZ1" and "stream_sid" not in m for m in out)
    assert [m["mark"]["name"] for m in out if m["event"] == "mark"] == ["0:0.100", "0:0.200"]


def test_marks_twilio_returns_on_clear_never_count_as_heard():
    """Twilio returns pending marks at once on `clear`: they are for audio nobody heard."""

    async def main():
        socket = Socket([start_event()])
        transport = TwilioTransport(socket)
        await transport.start(timeout=1)
        await transport.send_audio(tone(0.3, 8000))
        transport._on_mark("0:0.100")  # played
        await transport.clear()
        transport._on_mark("0:0.200")  # returned by clear, never played
        transport._on_mark("0:0.300")
        return socket.out, transport.played_seconds()

    out, played = asyncio.run(main())
    assert played == pytest.approx(0.1)
    assert out[-1] == {"event": "clear", "streamSid": "MZ1"}
