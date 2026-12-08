"""M11: pre-recorded synthetic utterances through the gateway with the fake recogniser.

The audio is real synthetic speech (pauses between words included); the recogniser is the
fake, so this checks turn-taking on speech, not recognition. Recognition is checked live in
tests/live/test_voice_live.py.
"""

import asyncio

from app.voice.gateway import VoiceSession
from app.voice.speech import FakeSTT, FakeTTS
from app.voice.transport import FakeTransport
from tests.voice.audio_fixtures import load, manifest
from tests.voice.test_gateway import ScriptedConversation, until

ORDER = ["hi_identity_yes", "hi_order", "en_switch", "en_order", "en_confirm"]


def test_each_recorded_utterance_is_one_retailer_turn():
    texts = [manifest()[name]["text"] for name in ORDER]
    transport = FakeTransport()
    stt = FakeSTT(texts, threshold=300.0, silence_ms=500)
    conversation = ScriptedConversation(["Namaste ji."] + ["Ji."] * len(ORDER))
    session = VoiceSession(
        transport, stt, FakeTTS(seconds_per_char=0.002), conversation, language="Hindi"
    )

    async def main():
        runner = asyncio.create_task(session.run())
        for turn, name in enumerate(ORDER, start=1):
            await until(lambda t=turn: len(session.timings) == t)
            await transport.say(load(name))
        await until(lambda: len(session.timings) == len(ORDER) + 1)
        await transport.hang_up()
        await asyncio.wait_for(runner, timeout=10)

    asyncio.run(main())
    assert conversation.utterances == texts
    assert conversation.interruptions == []  # no turn was split or talked over
