"""Synthetic retailer utterances (scripts/make_audio_fixtures.py): 16 kHz mono PCM16 WAV."""

import json
import wave
from functools import lru_cache
from pathlib import Path

AUDIO = Path(__file__).resolve().parents[1] / "fixtures" / "audio"


@lru_cache
def manifest() -> dict[str, dict]:
    entries = json.loads((AUDIO / "manifest.json").read_text(encoding="utf-8"))
    return {entry["id"]: entry for entry in entries}


def load(name: str) -> bytes:
    with wave.open(str(AUDIO / f"{name}.wav"), "rb") as wav:
        assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (16000, 1, 2)
        return wav.readframes(wav.getnframes())
