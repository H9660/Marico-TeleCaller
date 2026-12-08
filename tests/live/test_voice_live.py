"""M11 live: the recorded utterances through the gateway with real Sarvam STT and TTS.

Opt-in (`pytest -m live tests/live/test_voice_live.py`), costs a few rupees of Sarvam credit.
The conversation is scripted (no LLM), so the timings are the speech stages only:
- end of the retailer's speech -> final transcript (STT, with VAD end-of-turn silence);
- first sentence sent -> first audio (TTS);
- retailer starts speaking -> Sarvam reports speech (barge-in detection) -> playback cleared.
A report is written to reports/voice/ (git-ignored). Transcript text is compared, not stored.
"""

import asyncio
import difflib
import json
import re
import statistics
import time
import unicodedata
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core.config import Settings
from app.voice.gateway import VoiceSession
from app.voice.sarvam import SarvamSTT, SarvamTTS
from app.voice.transport import FakeTransport
from tests.voice.audio_fixtures import load, manifest
from tests.voice.test_gateway import ScriptedConversation, until

pytestmark = pytest.mark.live

SETTINGS = Settings()
if SETTINGS.sarvam_api_key is None:
    pytest.skip("no SARVAM_API_KEY in .env", allow_module_level=True)

KEY = SETTINGS.sarvam_api_key.get_secret_value()
LEAD_S = 0.3  # each fixture starts with 0.3 s of silence
TRAIL_S = 1.2  # and ends with 1.2 s of silence
REPORT = Path(__file__).resolve().parents[2] / "reports" / "voice"


def _normal(text: str) -> str:
    text = unicodedata.normalize("NFC", text).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()


def similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _normal(a), _normal(b)).ratio()


class RecordingConversation(ScriptedConversation):
    """Records the transcript and language metadata of each turn (in memory only)."""

    def __init__(self, replies, **kwargs):
        super().__init__(replies, **kwargs)
        self.transcripts = []

    async def respond(self, utterance, transcript):
        self.transcripts.append(transcript)
        return await super().respond(utterance, transcript)


def _session(conversation, language="Hindi"):
    transport = FakeTransport()
    session = VoiceSession(
        transport,
        SarvamSTT(
            KEY,
            stream_type=SETTINGS.sarvam_stt_stream_type,
            silence_ms=SETTINGS.sarvam_stt_silence_ms,
        ),
        SarvamTTS(KEY, model=SETTINGS.sarvam_tts_model),
        conversation,
        language=language,
    )
    return session, transport


def _stats(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return "-"
    p95 = values[min(len(values) - 1, int(0.95 * len(values)))]
    p50 = statistics.median(values)
    return f"p50 {p50:.0f} / p95 {p95:.0f} / max {values[-1]:.0f} (n={len(values)})"


def test_recorded_utterances_are_recognised_and_timed():
    order = ["hi_identity_yes", "hi_order", "hi_confirm", "en_switch", "en_order", "en_confirm"]
    languages = ["Hindi", "Hindi", "Hindi", "English", "English", "English", "English"]
    replies = ["नमस्ते जी, मैं मारिको से बोल रही हूँ।"] + [
        "जी, बिल्कुल।" if lang == "Hindi" else "Sure." for lang in languages[1:]
    ]
    conversation = RecordingConversation(replies, languages=languages)
    session, transport = _session(conversation)

    speech_ends = []  # when each utterance's speech really ended (its trailing silence began)

    async def main():
        runner = asyncio.create_task(session.run())
        for turn, name in enumerate(order, start=1):
            await until(lambda t=turn: len(session.timings) == t, timeout=20)
            audio = load(name)
            started = time.monotonic()
            await transport.say(audio, paced=True)
            speech_ends.append(started + len(audio) / 32000 - TRAIL_S)
        await until(lambda: len(session.timings) == len(order) + 1, timeout=20)
        await transport.hang_up()
        await asyncio.wait_for(runner, timeout=20)

    asyncio.run(main())
    rows = []
    for name, transcript in zip(order, conversation.transcripts, strict=True):
        rows.append((name, round(similarity(transcript.text, manifest()[name]["text"]), 2)))
    turns = session.timings[1:]
    true_final = [
        (t.at - end) * 1000 for t, end in zip(conversation.transcripts, speech_ends, strict=True)
    ]
    report = {
        "similarity": rows,
        "speech really ended -> final transcript (ms)": _stats(true_final),
        "per turn: speech end -> final / tts first audio / first audio out (ms)": [
            [round(f), t.tts_first_audio_ms, t.first_audio_out_ms]
            for f, t in zip(true_final, turns, strict=True)
        ],
        "opening tts_first_audio_ms": session.timings[0].tts_first_audio_ms,
        "stt_final_ms": _stats([t.stt_final_ms for t in turns]),
        "tts_first_audio_ms": _stats([t.tts_first_audio_ms for t in session.timings]),
        "first_audio_out_ms (scripted reply, no LLM)": _stats(
            [t.first_audio_out_ms for t in turns]
        ),
    }
    _write("turns", report)
    assert len(conversation.transcripts) == len(order), "a turn was split or lost"
    assert all(score >= 0.6 for _, score in rows), rows
    assert session.language == "English"  # the recogniser was reopened in English


def test_barge_in_detection_and_stop_on_real_speech():
    """The agent reads a long reply; the retailer talks over it, five times."""
    long_reply = (
        "आपका ऑर्डर है: पैराशूट नारियल तेल पाँच सौ एमएल, दस पीस। "
        "सफोला गोल्ड एक लीटर, चार पैक। निहार शांति आंवला, बीस पीस। "
        "कुल रकम दो हज़ार चार सौ रुपये है। क्या मैं यह ऑर्डर कन्फर्म कर दूँ?"
    )
    runs = 5
    conversation = RecordingConversation(["नमस्ते जी।"] + [long_reply, "जी, बोलिए।"] * runs)
    session, transport = _session(conversation)
    detection, stops = [], []

    async def main():
        runner = asyncio.create_task(session.run())
        await until(lambda: len(session.timings) == 1, timeout=20)
        for _ in range(runs):
            done = len(session.timings)
            await transport.say(load("hi_order"), paced=True)  # ask; the long reply follows
            await until(
                lambda d=done: session.state == "SPEAKING" and len(session.timings) == d,
                timeout=20,
            )
            await asyncio.sleep(1.5)  # the retailer lets the agent talk for a moment
            starts = len(session.speech_starts)
            fed = time.monotonic()
            await transport.say(load("hi_confirm"), paced=True)
            await until(lambda s=starts: len(session.speech_starts) > s, timeout=10)
            detection.append((session.speech_starts[starts] - (fed + LEAD_S)) * 1000)
            await until(lambda d=done: len(session.timings) >= d + 2, timeout=20)
            stops.append(session.timings[done].barge_in_stop_ms)  # the interrupted reply
        await transport.hang_up()
        await asyncio.wait_for(runner, timeout=20)

    asyncio.run(main())
    interrupted = [t for t in session.timings if t.interrupted]
    _write(
        "barge_in",
        {
            "speech start -> Sarvam vad.speech_start (ms)": _stats(detection),
            "vad.speech_start -> playback cleared, gateway (ms)": _stats(stops),
            "interrupted replies": len(interrupted),
            "tts_first_audio_ms": _stats([t.tts_first_audio_ms for t in session.timings]),
        },
    )
    assert len(interrupted) == runs
    assert all(t.sentences_heard < t.sentences for t in interrupted)


def _write(name: str, report: dict) -> None:
    REPORT.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    (REPORT / f"{name}-{stamp}.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\n{name}: {json.dumps(report, ensure_ascii=False, indent=2)}")
