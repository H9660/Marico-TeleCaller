"""Live probe of Sarvam's streaming TTS and STT WebSockets (spike S2).

Confirms the contract in docs/integrations/sarvam.md against the real service and measures
latency. It speaks a synthetic agent sentence with streaming TTS, streams that audio into
realtime STT at real-time pace, and checks the transcript against the sentence. It also
times the barge-in path: closing a TTS socket mid-reply and opening a fresh one.

Usage (from the repo root; needs SARVAM_API_KEY in .env; spends a little credit):
    python scripts/probe_sarvam.py [--runs 3] [--langs hi-IN,en-IN] [--sample-rate 16000]
        [--stream-type balanced] [--silence-ms 1000] [--save-dir DIR] [--show-text]
        [--stt-language auto] [--mode codemix]

`--stt-language auto` asks STT to detect the language (each final then carries `language`
and `language_confidence`, printed per run). The language `hi-en` speaks a Hinglish line
with the Hindi voice, to see how detection treats code-mixing.

Only synthetic sentences are used. Transcripts are not printed unless --show-text is given.
The key is never printed.
"""

import argparse
import asyncio
import base64
import difflib
import io
import json
import statistics
import time
import unicodedata
import wave
from pathlib import Path
from urllib.parse import urlencode

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]


class ProbeSettings(BaseSettings):
    """Spike code stays out of backend/ (plan, M0), so the key is read here."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")
    sarvam_api_key: SecretStr | None = None


TTS_URL = "wss://api.sarvam.ai/text-to-speech/ws"
STT_URL = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
TTS_MODEL = "bulbul:v4-flash"
STT_MODEL = "saaras:v4"
CHUNK_SECONDS = 0.1  # the docs recommend ~100 ms audio_input frames
TRAILING_SILENCE_SECONDS = 2.0  # lets VAD endpointing (silence_duration_ms 1000) fire

# Synthetic agent lines (no real people), Indic text in native script as the TTS docs advise.
SENTENCES = {
    "hi-IN": "नमस्ते, मैं मैरिको की तरफ़ से बोल रही हूँ। आपको पैराशूट नारियल तेल के कितने डिब्बे चाहिए?",
    "en-IN": (
        "Hello, I am calling from Marico. How many cases of Parachute coconut oil do you need?"
    ),
}
SENTENCES.update(
    {
        "ta-IN": "வணக்கம், நான் மாரிகோ நிறுவனத்திலிருந்து பேசுகிறேன். உங்களுக்கு பாராசூட் தேங்காய் எண்ணெய் எத்தனை பெட்டிகள் வேண்டும்?",  # noqa: E501
        "gu-IN": "નમસ્તે, હું મેરિકો તરફથી બોલું છું. તમને પેરાશૂટ નાળિયેર તેલના કેટલા ડબ્બા જોઈએ છે?",  # noqa: E501
        "mr-IN": "नमस्कार, मी मॅरिकोकडून बोलत आहे. तुम्हाला पॅराशूट खोबरेल तेलाचे किती डबे हवे आहेत?",  # noqa: E501
        "te-IN": "నమస్కారం, నేను మారికో నుండి మాట్లాడుతున్నాను. మీకు పారాచూట్ కొబ్బరి నూనె ఎన్ని పెట్టెలు కావాలి?",  # noqa: E501
        "kn-IN": "ನಮಸ್ಕಾರ, ನಾನು ಮ್ಯಾರಿಕೋ ಕಡೆಯಿಂದ ಮಾತನಾಡುತ್ತಿದ್ದೇನೆ. ನಿಮಗೆ ಪ್ಯಾರಾಶೂಟ್ ತೆಂಗಿನ ಎಣ್ಣೆಯ ಎಷ್ಟು ಡಬ್ಬಿಗಳು ಬೇಕು?",  # noqa: E501
        "bn-IN": "নমস্কার, আমি ম্যারিকো থেকে বলছি। আপনার কত বাক্স প্যারাসুট নারকেল তেল লাগবে?",  # noqa: E501
        "ml-IN": "നമസ്കാരം, ഞാൻ മാരികോയിൽ നിന്നാണ് വിളിക്കുന്നത്. നിങ്ങൾക്ക് പാരച്യൂട്ട് വെളിച്ചെണ്ണയുടെ എത്ര പെട്ടികൾ വേണം?",  # noqa: E501
        "od-IN": "ନମସ୍କାର, ମୁଁ ମାରିକୋ ତରଫରୁ କହୁଛି। ଆପଣଙ୍କୁ ପାରାସୁଟ୍ ନଡ଼ିଆ ତେଲର କେତେ ବାକ୍ସ ଦରକାର?",  # noqa: E501
    }
)
# Personas from Sarvam's voices page (v4-flash names are model-specific). Customer or
# conversational styles where the language has one; Tamil has only ads/narration/suspense.
# Malayalam and Odia have no v4-flash persona ("works with any v4 persona"), so a Hindi
# customer voice is tried for them.
SPEAKERS = {
    "hi-IN": "aparna_hi_customer",
    "en-IN": "simran_en_customer",
    "ta-IN": "aravind_ta_ads",
    "gu-IN": "pooja_gu_customer",
    "mr-IN": "ishita_mr_conversational",
    "te-IN": "pooja_te_conversation",
    "kn-IN": "chaitra_kn_conversation",
    "bn-IN": "roopa_bn_conversational",
    "ml-IN": "aparna_hi_customer",
    "od-IN": "aparna_hi_customer",
}
# Code-mixed: spoken by the Hindi voice (TTS code hi-IN), heard by STT as whatever it detects.
SENTENCES["hi-en"] = "हाँ जी, Parachute के दस boxes भेज दो, और payment next week करूँगा।"
SPEAKERS["hi-en"] = SPEAKERS["hi-IN"]
TTS_LANG = {"hi-en": "hi-IN"}
# Realtime STT spells Odia "or-IN"; TTS spells it "od-IN".
STT_CODES = {"od-IN": "or-IN"}


def _headers(key: str) -> dict[str, str]:
    return {"api-subscription-key": key}


def _pcm(chunks: list[bytes]) -> tuple[bytes, bool]:
    """Raw 16-bit PCM from the TTS chunks. Reports whether a WAV header came back, since the
    docs say linear16 is raw PCM but do not show an example."""
    data = b"".join(chunks)
    if data[:4] == b"RIFF":
        with wave.open(io.BytesIO(data)) as w:
            return w.readframes(w.getnframes()), True
    return data, False


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFC", text).lower()
    # Keep letters, combining vowel signs (Devanagari matras are category M) and spaces.
    kept = "".join(
        ch for ch in text if ch.isspace() or unicodedata.category(ch)[0] in ("L", "M", "N")
    )
    return " ".join(kept.split())


async def tts(key: str, lang: str, rate: int) -> dict:
    query = urlencode({"model": TTS_MODEL, "send_completion_event": "true"})
    t0 = time.perf_counter()
    async with connect(f"{TTS_URL}?{query}", additional_headers=_headers(key)) as ws:
        t_open = time.perf_counter()
        await ws.send(
            json.dumps(
                {
                    "type": "config",
                    "data": {
                        "language_code": TTS_LANG.get(lang, lang),
                        "speaker": SPEAKERS[lang],
                        "output_audio_codec": "linear16",
                        "speech_sample_rate": rate,
                    },
                }
            )
        )
        await ws.send(json.dumps({"type": "text", "data": {"text": SENTENCES[lang]}}))
        await ws.send(json.dumps({"type": "flush"}))
        t_sent = time.perf_counter()
        chunks, content_types, t_first = [], set(), None
        async for raw in ws:
            msg = json.loads(raw)
            if msg.get("type") == "audio":
                t_first = t_first or time.perf_counter()
                content_types.add(msg["data"].get("content_type"))
                chunks.append(base64.b64decode(msg["data"]["audio"]))
            elif msg.get("type") == "event" and msg["data"].get("event_type") == "final":
                break
            elif msg.get("type") == "error":
                raise RuntimeError(
                    f"TTS error {msg['data'].get('code')}: {msg['data'].get('message')}"
                )
        t_final = time.perf_counter()
    pcm, had_wav_header = _pcm(chunks)
    return {
        "connect": t_open - t0,
        "first_audio": (t_first or t_final) - t_sent,
        "complete": t_final - t_sent,
        "pcm": pcm,
        "chunks": len(chunks),
        "content_types": sorted(c for c in content_types if c),
        "wav_header": had_wav_header,
        "audio_seconds": len(pcm) / (2 * rate),
    }


async def stt(
    key: str,
    lang: str,
    rate: int,
    pcm: bytes,
    stream_type: str,
    silence_ms: int,
    stt_language: str | None = None,
    mode: str | None = None,
) -> dict:
    query = urlencode(
        {
            "language_code": stt_language or STT_CODES.get(lang, TTS_LANG.get(lang, lang)),
            **({"mode": mode} if mode else {}),
            "model": STT_MODEL,
            "sample_rate": str(rate),
            "encoding": "linear16",
            "stream_type": stream_type,
            "silence_duration_ms": str(silence_ms),
        }
    )
    step = int(rate * CHUNK_SECONDS) * 2
    silence = b"\x00" * int(rate * TRAILING_SILENCE_SECONDS) * 2
    events: list[str] = []
    result: dict = {"partials": 0, "text": "", "first_partial": None, "final_after_speech": None}
    t0 = time.perf_counter()
    async with connect(f"{STT_URL}?{query}", additional_headers=_headers(key)) as ws:
        result["connect"] = time.perf_counter() - t0
        speech_end_sent: list[float] = []

        async def send_audio() -> None:
            audio = pcm + silence
            for i in range(0, len(audio), step):
                await ws.send(
                    json.dumps(
                        {
                            "event": "audio_input",
                            "audio": base64.b64encode(audio[i : i + step]).decode(),
                        }
                    )
                )
                if i + step >= len(pcm) and not speech_end_sent:
                    speech_end_sent.append(time.perf_counter())
                await asyncio.sleep(CHUNK_SECONDS)  # real-time pace, like a live caller
            await ws.send(json.dumps({"event": "end"}))

        sender = asyncio.create_task(send_audio())
        t_stream = time.perf_counter()
        async for raw in ws:
            msg = json.loads(raw)
            event = msg.get("event")
            events.append(event)
            if event == "transcript.partial":
                result["partials"] += 1
                result["first_partial"] = result["first_partial"] or time.perf_counter() - t_stream
            elif event == "transcript.final":
                result["text"] += (" " if result["text"] else "") + msg.get("text", "")
                result.setdefault("detected", []).append(
                    (msg.get("language"), msg.get("language_confidence"))
                )
                if speech_end_sent and result["final_after_speech"] is None:
                    result["final_after_speech"] = time.perf_counter() - speech_end_sent[0]
            elif event == "session.end":
                result["billed_audio_s"] = msg.get("audio_duration_s")
                break
            elif event == "error":
                print(
                    f"  STT error {msg.get('code')} fatal={msg.get('is_fatal')}: "
                    f"{msg.get('message')}"
                )
                if msg.get("is_fatal"):
                    break
        await sender
    result["events"] = sorted(set(e for e in events if e))
    return result


async def barge_in(key: str, lang: str, rate: int) -> dict:
    """No cancel message exists: close the socket after the first audio, then reopen."""
    query = urlencode({"model": TTS_MODEL, "send_completion_event": "true"})
    config = json.dumps(
        {
            "type": "config",
            "data": {
                "language_code": lang,
                "speaker": SPEAKERS[lang],
                "output_audio_codec": "linear16",
                "speech_sample_rate": rate,
            },
        }
    )
    ws = await connect(f"{TTS_URL}?{query}", additional_headers=_headers(key))
    await ws.send(config)
    await ws.send(json.dumps({"type": "text", "data": {"text": SENTENCES[lang] * 3}}))
    await ws.send(json.dumps({"type": "flush"}))
    async for raw in ws:
        if json.loads(raw).get("type") == "audio":
            break
    t0 = time.perf_counter()
    await ws.close()
    t_closed = time.perf_counter()
    async with connect(f"{TTS_URL}?{query}", additional_headers=_headers(key)) as fresh:
        await fresh.send(config)
        t_ready = time.perf_counter()
    return {"close": t_closed - t0, "reopen": t_ready - t_closed}


def _ms(values: list[float]) -> str:
    values = [v for v in values if v is not None]
    if not values:
        return "n/a"
    med, lo, hi = (statistics.median(values) * 1000, min(values) * 1000, max(values) * 1000)
    return f"median {med:.0f} ms (min {lo:.0f}, max {hi:.0f})"


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--langs", default="hi-IN,en-IN")
    parser.add_argument("--sample-rate", type=int, default=16000, choices=[8000, 16000])
    parser.add_argument("--stream-type", default="balanced", choices=["fast", "balanced"])
    parser.add_argument("--silence-ms", type=int, default=1000, help="VAD end-of-turn silence")
    parser.add_argument("--show-text", action="store_true")
    parser.add_argument("--save-dir", type=Path, help="save each TTS clip as WAV to listen to")
    parser.add_argument("--stt-language", help="STT language_code for every run, e.g. auto")
    parser.add_argument("--mode", help="STT mode, e.g. codemix (default: the service's)")
    args = parser.parse_args()

    settings = ProbeSettings()
    if settings.sarvam_api_key is None:
        print("SARVAM_API_KEY is not set in .env")
        return 1
    key = settings.sarvam_api_key.get_secret_value()

    ok = True
    for lang in args.langs.split(","):
        print(
            f"\n== {lang}  TTS {TTS_MODEL} / {SPEAKERS[lang]}  STT {STT_MODEL} {args.stream_type}"
            f"  {args.sample_rate} Hz linear16"
        )
        rows: dict[str, list] = {
            k: []
            for k in (
                "tts_connect",
                "tts_first",
                "tts_complete",
                "stt_connect",
                "stt_first_partial",
                "stt_final",
                "match",
                "close",
                "reopen",
            )
        }
        for run in range(args.runs):
            spoken = await tts(key, lang, args.sample_rate)
            if args.save_dir and run == 0:
                args.save_dir.mkdir(parents=True, exist_ok=True)
                with wave.open(str(args.save_dir / f"{lang}_{SPEAKERS[lang]}.wav"), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(args.sample_rate)
                    w.writeframes(spoken["pcm"])
            heard = await stt(
                key,
                lang,
                args.sample_rate,
                spoken["pcm"],
                args.stream_type,
                args.silence_ms,
                args.stt_language,
                args.mode,
            )
            if args.stt_language:
                print(f"  run {run + 1}: detected {heard.get('detected')}")
            match = difflib.SequenceMatcher(
                None, _normalise(SENTENCES[lang]), _normalise(heard["text"])
            ).ratio()
            cut = await barge_in(key, TTS_LANG.get(lang, lang), args.sample_rate)
            for k, v in (
                ("tts_connect", spoken["connect"]),
                ("tts_first", spoken["first_audio"]),
                ("tts_complete", spoken["complete"]),
                ("stt_connect", heard["connect"]),
                ("stt_first_partial", heard["first_partial"]),
                ("stt_final", heard["final_after_speech"]),
                ("match", match),
                ("close", cut["close"]),
                ("reopen", cut["reopen"]),
            ):
                rows[k].append(v)
            if run == 0:
                print(
                    f"  TTS: {spoken['chunks']} chunks, content_type {spoken['content_types']},"
                    f" WAV header {spoken['wav_header']}, {spoken['audio_seconds']:.1f}s of audio"
                )
                print(
                    f"  STT events seen: {heard['events']}; partials {heard['partials']};"
                    f" billed audio {heard.get('billed_audio_s')}s of"
                    f" {spoken['audio_seconds'] + TRAILING_SILENCE_SECONDS:.1f}s sent"
                    f" (last {TRAILING_SILENCE_SECONDS:.0f}s silence)"
                )
            if args.show_text:
                print(f"  said : {SENTENCES[lang]}\n  heard: {heard['text']}")
        ok &= min(rows["match"]) >= 0.6
        print(f"  TTS connect                {_ms(rows['tts_connect'])}")
        print(f"  TTS text sent -> 1st audio {_ms(rows['tts_first'])}")
        print(f"  TTS text sent -> complete  {_ms(rows['tts_complete'])}")
        print(f"  STT connect                {_ms(rows['stt_connect'])}")
        print(f"  STT stream -> 1st partial  {_ms(rows['stt_first_partial'])}")
        print(f"  STT end of speech -> final {_ms(rows['stt_final'])}")
        print(
            f"  Barge-in: close TTS socket {_ms(rows['close'])}; "
            f"reopen+config {_ms(rows['reopen'])}"
        )
        print(f"  Transcript match ratio     {', '.join(f'{m:.2f}' for m in rows['match'])}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
