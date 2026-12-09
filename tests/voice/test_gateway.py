"""M11: the Voice Gateway with fake STT and TTS, against both transports (no database).

The suite runs twice (plan M11 acceptance): over FakeTransport, and over BrowserTransport with
a real WebRTC peer (`kind="browser"`, needs Pipecat: Linux, Docker or CI). Playback runs in
real time on short synthetic audio, so what was heard is measured, not assumed.
"""

import asyncio
import os

import pytest

from app.voice.audio import duration, silence, tone
from app.voice.gateway import (
    END_TAIL_S,
    AgentReply,
    VoiceSession,
    segments_of,
    split_sentences,
)
from app.voice.speech import FakeSTT, FakeTTS, Transcript
from app.voice.transport import FakeTransport

RATE = 16000
SPOKEN = tone(0.3, RATE) + silence(0.3, RATE)  # one retailer utterance and the pause after it


class ScriptedConversation:
    """Stands in for the orchestrator: replies in order, records what the gateway reports."""

    def __init__(self, replies, *, language="Hindi", delay=0.0, languages=None, end_on=None):
        self.replies = list(replies)
        self.language = language
        self.languages = list(languages or [])
        self.delay = delay
        self.end_on = end_on
        self.turn = 0
        self.utterances: list[str] = []
        self.interruptions: list[tuple[int, str]] = []
        self.disconnects = 0

    def _next(self) -> AgentReply:
        self.turn += 1
        language = self.languages.pop(0) if self.languages else self.language
        return AgentReply(
            turn_no=self.turn,
            language=language,
            segments=segments_of(self.replies.pop(0)),
            ended=self.turn == self.end_on,
            model_ms=5,
            tool_ms=1,
        )

    async def open(self):
        return self._next()

    async def respond(self, utterance, transcript):
        self.utterances.append(utterance)
        if self.delay:
            await asyncio.sleep(self.delay)
        return self._next()

    async def interrupted(self, turn_no, heard_text):
        self.interruptions.append((turn_no, heard_text))

    async def disconnected(self):
        self.disconnects += 1


@pytest.fixture(params=["fake", "browser", "exotel", "twilio"])
def kind(request) -> str:
    if request.param == "browser":
        try:
            import pipecat.transports.smallwebrtc.transport  # noqa: F401
        except ImportError:
            if os.environ.get("REQUIRE_VOICE"):
                pytest.fail("REQUIRE_VOICE is set but Pipecat cannot be imported")
            pytest.skip("Pipecat not installed (pip install .[voice]; not on Windows)")
    return request.param


def new_transport(kind: str = "fake"):
    if kind == "browser":
        from tests.voice.browser_harness import BrowserHarness

        return BrowserHarness()
    if kind == "exotel":  # M13: Exotel's side simulated from its contract note
        from tests.voice.exotel_harness import ExotelHarness

        return ExotelHarness()
    if kind == "twilio":  # M13: Twilio's side simulated from its contract note
        from tests.voice.twilio_harness import TwilioHarness

        return TwilioHarness()
    return FakeTransport()


def run(session: VoiceSession, script) -> None:
    async def main():
        if hasattr(session.transport, "start"):  # a real WebRTC call to set up first
            await session.transport.start()
        runner = asyncio.create_task(session.run())
        await script()
        await asyncio.wait_for(runner, timeout=10)

    asyncio.run(main())


async def until(condition, timeout=5.0):
    for _ in range(int(timeout / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def make(kind, replies, transcripts=(), seconds_per_char=0.004, **conversation_options):
    transport = new_transport(kind)
    stt = FakeSTT(list(transcripts))
    tts = FakeTTS(seconds_per_char=seconds_per_char)
    conversation = ScriptedConversation(replies, **conversation_options)
    session = VoiceSession(transport, stt, tts, conversation, language="Hindi")
    return session, transport, stt, tts, conversation


def test_sentences_are_split_at_sentence_ends_and_tiny_pieces_merged():
    assert split_sentences("Ji. Parachute 500 ml, 10 piece. Kya main confirm kar doon?") == [
        "Ji. Parachute 500 ml, 10 piece.",
        "Kya main confirm kar doon?",
    ]
    assert split_sentences("नमस्ते जी, मैं मारिको से बोल रही हूँ। आपका ऑर्डर तैयार है। धन्यवाद") == [
        "नमस्ते जी, मैं मारिको से बोल रही हूँ।",
        "आपका ऑर्डर तैयार है। धन्यवाद",  # the short last piece rides with the one before
    ]
    assert split_sentences("नमस्ते जी। आपका ऑर्डर तैयार है।") == [
        "नमस्ते जी। आपका ऑर्डर तैयार है।"  # under 12 characters: merged forward
    ]
    assert split_sentences("Ok") == ["Ok"]


def test_a_greeting_and_a_reply_are_spoken_in_full_and_timed(kind):
    session, transport, stt, tts, conversation = make(
        kind,
        ["Namaste ji, main Marico se bol rahi hoon.", "Ji, Parachute 500 ml mil jayega."],
        transcripts=["Parachute chahiye"],
    )

    async def script():
        await until(lambda: len(session.timings) == 1)  # the greeting has been heard
        await transport.say(SPOKEN)
        await until(lambda: len(session.timings) == 2)
        await transport.hang_up()

    run(session, script)
    assert conversation.utterances == ["Parachute chahiye"]
    assert conversation.interruptions == []
    assert [t.spoken for t in tts.streams] == [
        ["Namaste ji, main Marico se bol rahi hoon."],
        ["Ji, Parachute 500 ml mil jayega."],
    ]
    # At the transport's own rate: a phone line is 8 kHz (M13), the others 16 kHz.
    sent = sum(duration(pcm, transport.output_rate) for pcm in transport.sent)
    assert sent == pytest.approx(transport.played_seconds(), abs=0.01)  # all of it was played
    opening, reply = session.timings
    assert opening.opening and opening.turn_no == 1 and opening.sentences_heard == 1
    assert reply.turn_no == 2 and not reply.interrupted
    for stage in ("stt_final_ms", "reply_first_ms", "tts_first_audio_ms", "first_audio_out_ms"):
        assert getattr(reply, stage) is not None, stage
    assert (reply.model_ms, reply.tool_ms) == (5, 1)
    assert transport.closed and stt.streams[0].closed


def test_barge_in_clears_playback_and_only_fully_played_sentences_count_as_heard(kind):
    """ADR-013: a sentence cut off part-way is not heard; the later ones never played."""
    long_reply = (
        "Aapka order: Parachute 500 ml, das piece. "
        "Saffola Gold ek litre, chaar pack. "
        "Nihar Shanti Amla, bees piece. Kya main confirm kar doon?"
    )
    per_char = 0.012  # the second sentence plays for ~0.4 s, well over the detection delay
    session, transport, stt, tts, conversation = make(
        kind,
        ["Namaste ji.", long_reply, "Ji, boliye."],
        transcripts=["Ek minute", "Haan"],
        seconds_per_char=per_char,
    )
    sentences = split_sentences(long_reply)

    async def script():
        await until(lambda: len(session.timings) == 1)
        before = transport.played_seconds()
        await transport.say(SPOKEN)
        first = len(sentences[0]) * per_char
        # into the second sentence by 50 ms, measured on the playback position
        await until(lambda: transport.played_seconds() - before >= first + 0.05)
        await transport.say(tone(0.3, RATE))  # the retailer talks over the agent
        await until(lambda: conversation.interruptions)
        await transport.say(silence(0.3, RATE))
        await until(lambda: len(session.timings) == 3)
        await transport.hang_up()

    run(session, script)
    assert conversation.interruptions == [(2, sentences[0])]
    assert transport.clears == 1
    interrupted = session.timings[1]
    assert interrupted.interrupted and interrupted.sentences_heard == 1
    assert interrupted.barge_in_stop_ms is not None and interrupted.barge_in_stop_ms < 100
    played_of_reply = transport.played_seconds()
    full = sum(len(s) for s in sentences) * per_char
    assert played_of_reply < full  # the rest was dropped, not played


def test_speech_while_the_reply_is_prepared_means_none_of_it_is_spoken(kind):
    session, transport, stt, tts, conversation = make(
        kind,
        ["Namaste ji.", "Yeh jawab kabhi nahi bola jayega.", "Ji, boliye."],
        transcripts=["Parachute", "Ruko"],
        delay=0.4,
    )

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.say(SPOKEN)
        await until(lambda: session.state == "PROCESSING")
        await transport.say(tone(0.2, RATE))  # speaks again before the reply is ready
        await until(lambda: conversation.interruptions)
        await transport.say(silence(0.3, RATE))
        await until(lambda: len(session.timings) == 3)
        await transport.hang_up()

    run(session, script)
    assert conversation.interruptions == [(2, "")]
    assert all("kabhi nahi" not in s for stream in tts.streams for s in stream.spoken)
    assert conversation.utterances == ["Parachute", "Ruko"]


def test_a_new_language_reaches_the_speech_recogniser_and_the_voice(kind):
    session, transport, stt, tts, conversation = make(
        kind,
        ["Namaste ji.", "Sure, let us speak in English."],
        transcripts=["English please"],
        languages=["Hindi", "English"],
    )

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.say(SPOKEN)
        await until(lambda: len(session.timings) == 2)
        await transport.hang_up()

    run(session, script)
    assert stt.streams[0].languages == ["Hindi", "English"]
    assert [s.language for s in tts.streams] == ["Hindi", "English"]


def test_the_agent_ending_the_call_closes_the_session_after_playback(kind):
    session, transport, stt, tts, conversation = make(
        kind, ["Namaste ji.", "Dhanyavaad, namaste."], transcripts=["Bas itna hi"], end_on=2
    )

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.say(SPOKEN)

    run(session, script)  # ends without a hang-up
    assert transport.closed and session.timings[-1].sentences_heard == 1


def test_the_line_stays_open_briefly_after_the_goodbye_so_it_is_not_cut_off(kind):
    """Live call, 2026-12-09: the closing sentence was cut off mid-word. The connection now
    stays open a moment after the goodbye was sent, while the retailer's side plays it out."""
    session, transport, stt, tts, conversation = make(
        kind, ["Namaste ji.", "Dhanyavaad, namaste."], transcripts=["Bas itna hi"], end_on=2
    )

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.say(SPOKEN)
        await until(lambda: len(session.timings) == 2)  # the goodbye has been sent in full
        assert not transport.closed
        await until(lambda: transport.closed, timeout=END_TAIL_S + 2)

    run(session, script)


def test_hanging_up_mid_reply_marks_it_unheard(kind):
    session, transport, stt, tts, conversation = make(
        kind, ["Namaste ji, main Marico ki taraf se bol rahi hoon, aaj ka order lena tha."]
    )

    async def script():
        await until(lambda: session.state == "SPEAKING")
        await transport.hang_up()

    run(session, script)
    assert conversation.interruptions == [(1, "")]
    assert transport.clears == 0  # nothing to clear on a dead line


def test_input_is_buffered_into_frames_and_converted_to_the_recogniser_rate():
    transport = FakeTransport(input_rate=8000)
    stt = FakeSTT([])
    conversation = ScriptedConversation(["Namaste."])
    session = VoiceSession(transport, stt, FakeTTS(), conversation, language="Hindi")

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.say(silence(1.0, 8000))
        await until(lambda: stt.streams[0].received >= 0.99)
        await transport.hang_up()

    run(session, script)
    assert stt.streams[0].received == pytest.approx(1.0, abs=0.01)  # 10 frames of 100 ms


# --- M12: failures of the speech providers and of the line ------------------------------


def make_faulty(replies, transcripts=(), *, tts_fail_opens=0, stt_fail_reopens=0, **options):
    transport = FakeTransport()
    stt = FakeSTT(list(transcripts), fail_reopens=stt_fail_reopens)
    tts = FakeTTS(fail_opens=tts_fail_opens, seconds_per_char=0.004)
    conversation = ScriptedConversation(replies, **options)
    session = VoiceSession(transport, stt, tts, conversation, language="Hindi", end_tail_s=0)
    return session, transport, stt, tts, conversation


def test_a_hang_up_is_reported_once_and_an_agent_ending_is_not():
    session, transport, stt, tts, conversation = make_faulty(["Namaste ji."])

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.hang_up()

    run(session, script)
    assert conversation.disconnects == 1

    ended, transport, *_rest, by_agent = make_faulty(
        ["Namaste ji.", "Dhanyavaad."], transcripts=["Bas"], end_on=2
    )

    async def ending():
        await until(lambda: len(ended.timings) == 1)
        await transport.say(SPOKEN)

    run(ended, ending)
    assert by_agent.disconnects == 0


def test_a_voice_that_fails_once_is_reopened_and_the_reply_is_heard():
    session, transport, stt, tts, conversation = make_faulty(["Namaste ji."], tts_fail_opens=1)

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.hang_up()

    run(session, script)
    assert tts.failed_opens == 1 and tts.streams[0].spoken == ["Namaste ji."]
    assert conversation.interruptions == []  # heard in full


def test_a_reply_the_voice_could_not_speak_is_recorded_as_not_heard():
    """A read-back nobody heard must not be confirmable (ADR-013): the turn is recorded as
    interrupted with nothing heard, and the call goes on."""
    session, transport, stt, tts, conversation = make_faulty(
        ["Namaste ji.", "Aapka order: Parachute 500 ml, das piece. Confirm karun?", "Ji."],
        transcripts=["Parachute das", "Haan"],
    )

    async def script():
        await until(lambda: len(session.timings) == 1)
        tts.fail_opens = 2  # the voice service goes down for the read-back
        await transport.say(SPOKEN)
        await until(lambda: len(session.timings) == 2)
        await transport.say(SPOKEN)  # the retailer goes on; the call is still live
        await until(lambda: len(session.timings) == 3)
        await transport.hang_up()

    run(session, script)
    assert conversation.interruptions == [(2, "")]
    assert conversation.utterances == ["Parachute das", "Haan"]
    assert session.timings[1].interrupted and session.timings[1].sentences_heard == 0


def test_a_recogniser_that_drops_is_reopened_and_hears_the_next_turn():
    session, transport, stt, tts, conversation = make_faulty(
        ["Namaste ji.", "Ji, boliye."], transcripts=["Parachute chahiye"]
    )

    async def script():
        await until(lambda: len(session.timings) == 1)
        stt.streams[0].drop()  # the provider closes the stream
        await until(lambda: len(stt.streams) == 2)
        await transport.say(SPOKEN)
        await until(lambda: len(session.timings) == 2)
        await transport.hang_up()

    run(session, script)
    assert conversation.utterances == ["Parachute chahiye"]
    assert stt.streams[0].closed and conversation.disconnects == 1


def test_a_recogniser_that_cannot_be_reopened_ends_the_call_as_a_disconnect():
    """A deaf line is worse than a closed one: the call ends and its outcome is recorded."""
    session, transport, stt, tts, conversation = make_faulty(["Namaste ji."], stt_fail_reopens=5)

    async def script():
        await until(lambda: len(session.timings) == 1)
        stt.streams[0].drop()

    run(session, script)  # ends without a hang-up
    assert transport.closed and conversation.disconnects == 1


def test_a_duplicate_final_transcript_starts_no_second_turn():
    session, transport, stt, tts, conversation = make_faulty(
        ["Namaste ji.", "Ji, das piece.", "Ji, phir se das."],
        transcripts=["Parachute das", "Parachute das"],
    )

    async def script():
        await until(lambda: len(session.timings) == 1)
        await transport.say(SPOKEN)
        await until(lambda: len(session.timings) == 2)
        stt.streams[0].inject(Transcript("Parachute das", final=True))  # sent twice
        await asyncio.sleep(0.2)
        assert conversation.utterances == ["Parachute das"]
        await transport.say(SPOKEN)  # the retailer really says it again: new speech
        await until(lambda: len(session.timings) == 3)
        await transport.hang_up()

    run(session, script)
    assert conversation.utterances == ["Parachute das", "Parachute das"]
