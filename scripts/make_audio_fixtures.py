"""Generate the synthetic retailer utterances used by the voice tests (plan M11).

Synthetic speech from Sarvam TTS, in a different voice from the agent's. Each utterance is
written as 16 kHz mono PCM16 WAV with leading and trailing silence, and listed in
tests/fixtures/audio/manifest.json with its exact text. Run once; the files are committed.

    .venv/Scripts/python.exe scripts/make_audio_fixtures.py
"""

import asyncio
import json
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings  # noqa: E402
from app.voice.audio import silence  # noqa: E402
from app.voice.sarvam import SarvamTTS  # noqa: E402
from app.voice.speech import SegmentDone, TTSAudio  # noqa: E402

OUT = ROOT / "tests" / "fixtures" / "audio"
RATE = 16000
# Retailer voices: Sarvam's customer-care picks other than the agent's (contract note).
RETAILER_VOICES = {"Hindi": "shubh_hi_customer", "English": "aparna_en_companion"}
UTTERANCES = [
    ("hi_identity_yes", "Hindi", "हाँ जी, बोलिए।"),
    ("hi_order", "Hindi", "पैराशूट पाँच सौ एमएल के दस पीस भेज दो।"),
    ("hi_confirm", "Hindi", "हाँ, कन्फर्म कर दो।"),
    ("en_switch", "English", "Can we talk in English please?"),
    ("en_order", "English", "Send twelve pieces of Parachute coconut oil, five hundred ml."),
    ("en_confirm", "English", "Yes, please confirm the order."),
]


async def synthesise(tts: SarvamTTS, language: str, text: str) -> bytes:
    stream = await tts.open(language, RATE)
    await stream.speak(text)
    audio = b""
    async for event in stream.events():
        if isinstance(event, TTSAudio):
            audio += event.pcm
        elif isinstance(event, SegmentDone):
            break
    await stream.close()
    return audio


async def main() -> None:
    key = Settings().sarvam_api_key
    if key is None:
        raise SystemExit("SARVAM_API_KEY is not set")
    tts = SarvamTTS(key.get_secret_value(), keep_spare=False, voices=RETAILER_VOICES)
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = []
    for name, language, text in UTTERANCES:
        pcm = silence(0.3, RATE) + await synthesise(tts, language, text) + silence(1.2, RATE)
        with wave.open(str(OUT / f"{name}.wav"), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(RATE)
            wav.writeframes(pcm)
        manifest.append({"id": name, "language": language, "text": text})
        print(f"{name}: {len(pcm) / (2 * RATE):.1f} s")
    (OUT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    asyncio.run(main())
