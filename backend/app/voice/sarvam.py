"""Sarvam streaming STT and TTS adapters (ADR-020), built from docs/integrations/sarvam.md.

Only fields recorded in that contract note are used. The API key goes in the
`api-subscription-key` header and never appears in logs or reprs.

STT (`saaras:v4`, realtime WebSocket): `audio_input` frames in; `vad.speech_start`,
`vad.speech_end`, `transcript.partial` and `transcript.final` out. The call's language is fixed
per socket; a language switch reopens the socket at a turn boundary (the contract note does
not record the exact `config.update` payload, so it is not used). Audio sent while reopening
is buffered and sent on the new socket.

TTS (`bulbul:v4-flash`, WebSocket): `config` first, then per sentence `text` + `flush`; audio
chunks come back, then a `final` event per flush. There is no cancel message: closing the
socket is the cancel, so one spare socket per language is kept open and configured.
"""

import asyncio
import base64
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator
from urllib.parse import urlencode

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

from app.voice.speech import (
    SegmentDone,
    SpeechEnded,
    SpeechStarted,
    STTEvent,
    Transcript,
    TTSAudio,
    TTSEvent,
)

log = logging.getLogger(__name__)

STT_URL = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
TTS_URL = "wss://api.sarvam.ai/text-to-speech/ws"

# Workbook language -> Sarvam codes (contract note: Odia is or-IN for STT, od-IN for TTS;
# Assamese has STT only).
STT_CODES = {
    "Hindi": "hi-IN",
    "English": "en-IN",
    "Tamil": "ta-IN",
    "Gujarati": "gu-IN",
    "Marathi": "mr-IN",
    "Telugu": "te-IN",
    "Kannada": "kn-IN",
    "Bengali": "bn-IN",
    "Malayalam": "ml-IN",
    "Odia": "or-IN",
    "Assamese": "as-IN",
}
TTS_CODES = {lang: code for lang, code in STT_CODES.items() if lang != "Assamese"} | {
    "Odia": "od-IN"
}
# Voices used live in S2 (contract note "Measured"). Tamil has no customer persona; Malayalam
# and Odia are spoken by a Hindi persona. The owner's listening check is pending.
VOICES = {
    "Hindi": "aparna_hi_customer",
    "English": "simran_en_customer",
    "Tamil": "aravind_ta_ads",
    "Gujarati": "pooja_gu_customer",
    "Marathi": "ishita_mr_conversational",
    "Telugu": "pooja_te_conversation",
    "Kannada": "chaitra_kn_conversation",
    "Bengali": "roopa_bn_conversational",
    "Malayalam": "aparna_hi_customer",
    "Odia": "aparna_hi_customer",
}
SPARE_MAX_AGE_S = 45.0  # the TTS socket closes after 60 s without a message


class SarvamError(Exception):
    """A provider failure. The message never contains the key."""


# --- STT ---------------------------------------------------------------------------------


class SarvamSTTStream:
    def __init__(self, stt: "SarvamSTT", language: str) -> None:
        self._stt = stt
        self.language = language
        self.sample_rate = stt.sample_rate
        self._ws: ClientConnection | None = None
        self._events: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self._reader: asyncio.Task | None = None
        self._reopening: list[bytes] | None = None  # audio held while the socket reopens
        self._closed = False

    async def start(self) -> None:
        self._ws = await self._stt.connect(self.language)
        self._reader = asyncio.create_task(self._read(self._ws))

    async def _read(self, ws: ClientConnection) -> None:
        try:
            async for raw in ws:
                event = self._parse(json.loads(raw))
                if event is not None:
                    await self._events.put(event)
        except ConnectionClosed:
            pass
        except Exception:  # noqa: BLE001 - a broken stream ends the events, never the call
            log.exception("sarvam_stt_read_failed")
        if ws is self._ws and not self._closed and self._reopening is None:
            await self._events.put(None)  # the provider closed the stream

    @staticmethod
    def _parse(message: dict) -> STTEvent | None:
        kind = message.get("event")
        now = time.monotonic()
        if kind == "vad.speech_start":
            return SpeechStarted(at=now)
        if kind == "vad.speech_end":
            return SpeechEnded(at=now)
        if kind in ("transcript.partial", "transcript.final"):
            return Transcript(
                text=message.get("text", ""),
                final=kind == "transcript.final",
                language=message.get("language"),
                language_confidence=message.get("language_confidence"),
                at=now,
            )
        if kind == "error":
            log.warning(
                "sarvam_stt_error",
                extra={"code": message.get("code"), "fatal": message.get("is_fatal")},
            )
        return None

    async def send(self, pcm: bytes) -> None:
        if self._closed:
            return
        if self._reopening is not None:
            self._reopening.append(pcm)
            return
        payload = {"event": "audio_input", "audio": base64.b64encode(pcm).decode()}
        with contextlib.suppress(ConnectionClosed):
            await self._ws.send(json.dumps(payload))

    async def events(self) -> AsyncIterator[STTEvent]:
        while (event := await self._events.get()) is not None:
            yield event

    async def set_language(self, language: str) -> None:
        if self._stt.auto_language:  # STT detects every utterance: nothing to reopen
            self.language = language
            return
        if language == self.language or self._closed:
            return
        self._reopening = []
        old, old_reader = self._ws, self._reader
        self.language = language
        try:
            self._ws = await self._stt.connect(language)
            self._reader = asyncio.create_task(self._read(self._ws))
        finally:
            held, self._reopening = self._reopening, None
        await _close(old, old_reader)
        for pcm in held:
            await self.send(pcm)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._ws is not None:
            with contextlib.suppress(ConnectionClosed):
                await self._ws.send(json.dumps({"event": "end"}))
        await _close(self._ws, self._reader)
        await self._events.put(None)


class SarvamSTT:
    def __init__(
        self,
        api_key: str,
        *,
        sample_rate: int = 16000,
        stream_type: str = "fast",
        silence_ms: int = 600,
        mode: str = "codemix",
        url: str = STT_URL,
        auto_language: bool = False,
    ) -> None:
        """`mode="codemix"`: English words come back in Latin script and Indic words in their own
        script ("मेरा phone number है"). With `transcribe`, English speech came back in Devanagari
        and was detected as Hindi (M11 live call, 2026-12-09; docs/integrations/sarvam.md)."""
        self._key = api_key
        self.sample_rate = sample_rate
        # `language_code=auto`: each final carries `language` and `language_confidence`.
        self.auto_language = auto_language
        self._query = {
            "model": "saaras:v4",
            "stream_type": stream_type,
            "endpointing": "vad",
            "encoding": "linear16",
            "sample_rate": str(sample_rate),
            "silence_duration_ms": str(silence_ms),
            "mode": mode,
        }
        self._url = url

    def __repr__(self) -> str:
        return f"SarvamSTT(sample_rate={self.sample_rate})"

    async def connect(self, language: str) -> ClientConnection:
        code = "auto" if self.auto_language else STT_CODES[language]
        query = urlencode({**self._query, "language_code": code})
        try:
            return await connect(
                f"{self._url}?{query}",
                additional_headers={"api-subscription-key": self._key},
                max_size=None,
            )
        except Exception as exc:
            raise SarvamError(f"STT connect failed: {type(exc).__name__}") from None

    async def open(self, language: str) -> SarvamSTTStream:
        stream = SarvamSTTStream(self, language)
        await stream.start()
        return stream


# --- TTS ---------------------------------------------------------------------------------


class SarvamTTSStream:
    def __init__(self, ws: ClientConnection, language: str, sample_rate: int) -> None:
        self._ws = ws
        self.language = language
        self.sample_rate = sample_rate
        self._events: asyncio.Queue[TTSEvent | None] = asyncio.Queue()
        self._reader = asyncio.create_task(self._read())
        self._closed = False

    async def _read(self) -> None:
        try:
            async for raw in self._ws:
                message = json.loads(raw)
                kind, data = message.get("type"), message.get("data") or {}
                if kind == "audio":
                    await self._events.put(TTSAudio(base64.b64decode(data.get("audio", ""))))
                elif kind == "event" and data.get("event_type") == "final":
                    await self._events.put(SegmentDone())
                elif kind == "error":
                    # In-band and usually not fatal: the sentence ends without (more) audio.
                    log.warning("sarvam_tts_error", extra={"code": data.get("code")})
                    await self._events.put(SegmentDone())
        except ConnectionClosed:
            pass
        except Exception:  # noqa: BLE001
            log.exception("sarvam_tts_read_failed")
        await self._events.put(None)

    async def speak(self, text: str) -> None:
        if self._closed:
            return
        with contextlib.suppress(ConnectionClosed):
            await self._ws.send(json.dumps({"type": "text", "data": {"text": text}}))
            await self._ws.send(json.dumps({"type": "flush"}))

    async def events(self) -> AsyncIterator[TTSEvent]:
        while (event := await self._events.get()) is not None:
            yield event

    async def close(self) -> None:
        """The cancel: closing the socket stops generation (contract note)."""
        if self._closed:
            return
        self._closed = True
        await _close(self._ws, self._reader)
        await self._events.put(None)


class SarvamTTS:
    def __init__(
        self,
        api_key: str,
        *,
        model: str = "bulbul:v4-flash",
        pace: float = 1.0,
        url: str = TTS_URL,
        keep_spare: bool = True,
        voices: dict[str, str] | None = None,
    ) -> None:
        self._key = api_key
        self._voices = VOICES | (voices or {})
        self._url = f"{url}?{urlencode({'model': model, 'send_completion_event': 'true'})}"
        self._pace = pace
        self._keep_spare = keep_spare
        self._spares: dict[tuple[str, int], tuple[float, asyncio.Task]] = {}

    def __repr__(self) -> str:
        return "SarvamTTS()"

    async def _connect(self, language: str, sample_rate: int) -> ClientConnection:
        try:
            ws = await connect(
                self._url,
                additional_headers={"api-subscription-key": self._key},
                max_size=None,
                close_timeout=1,  # a cancelled reply's socket must not linger
            )
        except Exception as exc:
            raise SarvamError(f"TTS connect failed: {type(exc).__name__}") from None
        config = {
            "language_code": TTS_CODES[language],
            "speaker": self._voices[language],
            "output_audio_codec": "linear16",
            "speech_sample_rate": sample_rate,
            "pace": self._pace,
        }
        await ws.send(json.dumps({"type": "config", "data": config}))
        return ws

    def _prepare_spare(self, language: str, sample_rate: int) -> None:
        if self._keep_spare:
            task = asyncio.create_task(self._connect(language, sample_rate))
            self._spares[(language, sample_rate)] = (time.monotonic(), task)

    async def open(self, language: str, sample_rate: int) -> SarvamTTSStream:
        ws = None
        spare = self._spares.pop((language, sample_rate), None)
        if spare is not None:
            made, task = spare
            if time.monotonic() - made < SPARE_MAX_AGE_S:
                with contextlib.suppress(Exception):
                    ws = await task
            else:
                task.cancel()
                with contextlib.suppress(BaseException):
                    old = await task
                    await old.close()
        if ws is None:
            ws = await self._connect(language, sample_rate)
        self._prepare_spare(language, sample_rate)
        return SarvamTTSStream(ws, language, sample_rate)

    async def aclose(self) -> None:
        for _, task in self._spares.values():
            task.cancel()
            with contextlib.suppress(BaseException):
                ws = await task
                await ws.close()
        self._spares.clear()


async def _close(ws: ClientConnection | None, reader: asyncio.Task | None) -> None:
    if ws is not None:
        with contextlib.suppress(Exception):
            await ws.close()
    if reader is not None:
        reader.cancel()
        with contextlib.suppress(BaseException):
            await reader
