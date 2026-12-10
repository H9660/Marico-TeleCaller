"""M11: the Sarvam adapters against a local server that follows the contract note."""

import asyncio

import pytest

from app.voice.audio import silence, tone
from app.voice.gateway import VoiceSession
from app.voice.sarvam import STT_CODES, TTS_CODES, VOICES, SarvamError, SarvamSTT, SarvamTTS
from app.voice.speech import SegmentDone, SpeechEnded, SpeechStarted, Transcript, TTSAudio
from app.voice.transport import FakeTransport
from tests.voice.fake_sarvam import KEY, FakeSarvam
from tests.voice.test_gateway import ScriptedConversation, until

FRAME = bytes(3200)  # 100 ms at 16 kHz


def run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=10))


async def collect(stream, count):
    events = []
    async for event in stream.events():
        events.append(event)
        if len(events) == count:
            break
    return events


def test_stt_opens_with_the_documented_query_and_header_and_maps_events():
    async def main():
        async with FakeSarvam(["haan ji das piece"], speech_frames=2, final_frames=4) as server:
            stt = SarvamSTT(KEY, url=server.stt_url, silence_ms=600)
            stream = await stt.open("Hindi")
            for _ in range(4):
                await stream.send(FRAME)
            events = await collect(stream, 3)
            await stream.close()
            await asyncio.sleep(0.05)
            return server, events

    server, events = run(main())
    query = server.stt_connections[0]
    assert query == {
        "model": "saaras:v4",
        "stream_type": "fast",
        "endpointing": "vad",
        "encoding": "linear16",
        "sample_rate": "16000",
        "silence_duration_ms": "600",
        "mode": "codemix",
        "language_code": "hi-IN",
    }
    assert [type(e) for e in events] == [SpeechStarted, SpeechEnded, Transcript]
    assert events[2].final and events[2].text == "haan ji das piece"
    assert server.stt_frames[0] == [FRAME] * 4
    assert server.stt_messages[0][-1] == {"event": "end"}


def test_a_language_switch_reopens_the_recogniser_and_keeps_the_audio():
    async def main():
        async with FakeSarvam(final_frames=100) as server:
            stream = await SarvamSTT(KEY, url=server.stt_url).open("Hindi")
            await stream.send(FRAME)
            await stream.set_language("English")
            await stream.send(FRAME)
            await asyncio.sleep(0.1)
            await stream.close()
            await asyncio.sleep(0.05)
            return server

    server = run(main())
    assert [q["language_code"] for q in server.stt_connections] == ["hi-IN", "en-IN"]
    assert server.stt_frames[0] == [FRAME] and server.stt_frames[1] == [FRAME]


def test_auto_language_detects_each_utterance_and_never_reopens():
    """STT_AUTO_LANGUAGE (measured live on 10 languages and Hinglish, 2026-12-10): one socket
    for the whole call, and every final says which language it heard."""

    async def main():
        async with FakeSarvam(
            ["haan ji", "how much is it"],
            final_frames=2,
            speech_frames=1,
            detected=[("hi-IN", 1.0), ("en-IN", 0.99)],
        ) as server:
            stream = await SarvamSTT(KEY, url=server.stt_url, auto_language=True).open("Hindi")
            await stream.send(FRAME)
            await stream.send(FRAME)
            await stream.set_language("English")  # the reply moved: nothing to reopen
            await stream.send(FRAME)
            await stream.send(FRAME)
            events = [e for e in await collect(stream, 6) if isinstance(e, Transcript)]
            await stream.close()
            await asyncio.sleep(0.05)
            return server, events

    server, events = run(main())
    assert [q["language_code"] for q in server.stt_connections] == ["auto"]
    assert [(e.text, e.language, e.language_confidence) for e in events] == [
        ("haan ji", "hi-IN", 1.0),
        ("how much is it", "en-IN", 0.99),
    ]


def test_tts_configures_then_speaks_each_sentence_with_a_flush():
    async def main():
        async with FakeSarvam(chunks=3, chunk_ms=40) as server:
            tts = SarvamTTS(KEY, url=server.tts_url, keep_spare=False)
            stream = await tts.open("Odia", 16000)
            await stream.speak("Namaskar.")
            events = await collect(stream, 4)
            await stream.close()
            return server, events

    server, events = run(main())
    assert server.tts_connections[0] == {
        "model": "bulbul:v4-flash",
        "send_completion_event": "true",
    }
    config, text, flush = server.tts_messages[0][:3]
    assert config == {
        "type": "config",
        "data": {
            "language_code": "od-IN",  # Odia: od-IN for TTS, or-IN for STT
            "speaker": "aparna_hi_customer",
            "output_audio_codec": "linear16",
            "speech_sample_rate": 16000,
            "pace": 1.0,
        },
    }
    assert text == {"type": "text", "data": {"text": "Namaskar."}} and flush == {"type": "flush"}
    assert [type(e) for e in events] == [TTSAudio, TTSAudio, TTSAudio, SegmentDone]
    assert all(len(e.pcm) == 1280 for e in events[:3])  # 40 ms at 16 kHz, decoded


def test_a_provider_error_ends_the_sentence_without_audio():
    async def main():
        async with FakeSarvam() as server:
            stream = await SarvamTTS(KEY, url=server.tts_url, keep_spare=False).open("Hindi", 16000)
            await stream.speak("FAIL this one.")
            events = await collect(stream, 1)
            await stream.close()
            return events

    assert [type(e) for e in run(main())] == [SegmentDone]


def test_a_spare_tts_socket_is_ready_for_the_next_reply():
    async def main():
        async with FakeSarvam() as server:
            tts = SarvamTTS(KEY, url=server.tts_url)
            first = await tts.open("Hindi", 16000)
            # the spare is connected and already configured
            await until(lambda: len(server.tts_messages) == 2 and server.tts_messages[1])
            assert server.tts_messages[1][0]["type"] == "config"
            await first.close()  # a barge-in: close is the cancel
            second = await tts.open("Hindi", 16000)  # takes the spare, no new connect
            assert len(server.tts_connections) == 2
            await asyncio.sleep(0.05)
            await second.close()
            await tts.aclose()
            return server

    run(main())


def test_a_bad_key_fails_without_revealing_it():
    async def main():
        async with FakeSarvam() as server:
            with pytest.raises(SarvamError) as error:
                await SarvamSTT("not-the-key-123", url=server.stt_url).open("Hindi")
            assert "not-the-key-123" not in str(error.value)
            with pytest.raises(SarvamError):
                await SarvamTTS("not-the-key-123", url=server.tts_url).open("Hindi", 16000)
            return server

    assert run(main()).rejected == 2
    assert "not-the-key" not in repr(SarvamSTT("not-the-key-123"))
    assert "not-the-key" not in repr(SarvamTTS("not-the-key-123"))


def test_every_spoken_language_has_codes_and_a_voice():
    from app.language.codes import LANGUAGE_CODES, SPOKEN

    assert set(STT_CODES) == set(LANGUAGE_CODES)
    assert set(TTS_CODES) == set(VOICES) == SPOKEN
    assert STT_CODES["Odia"] == "or-IN" and TTS_CODES["Odia"] == "od-IN"


def test_the_gateway_runs_a_turn_over_the_sarvam_adapters():
    """Transport -> SarvamSTT -> conversation -> SarvamTTS -> transport, over WebSockets."""

    async def main():
        async with FakeSarvam(["Parachute chahiye"], speech_frames=2, final_frames=5) as server:
            transport = FakeTransport()
            conversation = ScriptedConversation(["Namaste ji.", "Ji, mil jayega."])
            session = VoiceSession(
                transport,
                SarvamSTT(KEY, url=server.stt_url),
                SarvamTTS(KEY, url=server.tts_url),
                conversation,
                language="Hindi",
            )
            runner = asyncio.create_task(session.run())
            await until(lambda: len(session.timings) == 1)
            await transport.say(tone(0.3, 16000) + silence(0.3, 16000))
            await until(lambda: len(session.timings) == 2)
            await transport.hang_up()
            await asyncio.wait_for(runner, timeout=5)
            return session, conversation, server

    session, conversation, server = run(main())
    assert conversation.utterances == ["Parachute chahiye"]
    assert session.timings[1].first_audio_out_ms is not None
    spoken = [m["data"]["text"] for ms in server.tts_messages for m in ms if m["type"] == "text"]
    assert spoken == ["Namaste ji.", "Ji, mil jayega."]
