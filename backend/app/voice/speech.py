"""Speech provider boundaries of the Voice Gateway (ADR-012, ADR-020, NFR-42).

Streaming STT: audio in, events out (speech started, speech ended, partial and final
transcripts with optional language metadata). The provider's VAD ends the retailer's turn and
its speech-start event is the barge-in trigger (docs/integrations/sarvam.md).

Streaming TTS: one stream per reply. `speak(text)` sends one sentence and flushes it; audio
comes back followed by one `SegmentDone` per sentence, so the gateway knows which audio
belongs to which sentence. `close()` cancels: Sarvam has no cancel message, so closing the
stream is the cancel (contract note).

Languages are workbook names ("Hindi"); adapters map them to provider codes. The fakes here
follow the same contracts and are used by the gateway tests.
"""

import asyncio
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol

from app.voice.audio import duration, rms, tone

# --- STT ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class SpeechStarted:
    at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class SpeechEnded:
    at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class Transcript:
    text: str
    final: bool
    language: str | None = None  # provider language code, when it reports one
    language_confidence: float | None = None
    at: float = field(default_factory=time.monotonic)


STTEvent = SpeechStarted | SpeechEnded | Transcript


class STTStream(Protocol):
    sample_rate: int

    async def send(self, pcm: bytes) -> None: ...

    def events(self) -> AsyncIterator[STTEvent]: ...

    async def set_language(self, language: str) -> None: ...

    async def close(self) -> None: ...


class SpeechToText(Protocol):
    async def open(self, language: str) -> STTStream: ...


class FakeSTTStream:
    """Energy VAD over the audio it receives; each completed utterance yields the next
    scripted transcript. Speech start fires after `start_ms` of loud audio."""

    def __init__(
        self,
        transcripts: list[str],
        *,
        sample_rate: int = 16000,
        threshold: float = 1000.0,
        start_ms: int = 40,
        silence_ms: int = 200,
        final_delay: float = 0.0,
        language_code: str | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self._transcripts = list(transcripts)
        self._threshold = threshold
        self._start_s = start_ms / 1000
        self._silence_s = silence_ms / 1000
        self._final_delay = final_delay
        self._language_code = language_code
        self._events: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self._loud_s = 0.0
        self._quiet_s = 0.0
        self._speaking = False
        self.languages: list[str] = []
        self.received = 0.0  # seconds of audio received
        self.closed = False

    async def send(self, pcm: bytes) -> None:
        seconds = duration(pcm, self.sample_rate)
        self.received += seconds
        if rms(pcm) > self._threshold:
            self._loud_s += seconds
            self._quiet_s = 0.0
            if not self._speaking and self._loud_s >= self._start_s:
                self._speaking = True
                await self._events.put(SpeechStarted())
        else:
            self._quiet_s += seconds
            if self._speaking and self._quiet_s >= self._silence_s:
                self._speaking, self._loud_s = False, 0.0
                await self._events.put(SpeechEnded())
                text = self._transcripts.pop(0) if self._transcripts else ""
                if self._final_delay:
                    await asyncio.sleep(self._final_delay)
                await self._events.put(Transcript(text, final=True, language=self._language_code))
            elif not self._speaking:
                self._loud_s = 0.0

    async def events(self) -> AsyncIterator[STTEvent]:
        while (event := await self._events.get()) is not None:
            yield event

    async def set_language(self, language: str) -> None:
        self.languages.append(language)

    async def close(self) -> None:
        self.closed = True
        await self._events.put(None)

    # --- fault injection for tests (M12) ---
    def drop(self) -> None:
        """The provider closes the stream mid-call."""
        self._events.put_nowait(None)

    def inject(self, event: STTEvent) -> None:
        """An event the provider sends unprompted, e.g. a duplicate final transcript."""
        self._events.put_nowait(event)


class FakeSTT:
    """`fail_reopens`: how many opens after the first fail (M12 fault injection). A reopened
    stream carries on with the transcripts not yet used."""

    def __init__(self, transcripts: list[str], *, fail_reopens: int = 0, **options) -> None:
        self._transcripts = list(transcripts)
        self._options = options
        self._fail_reopens = fail_reopens
        self.streams: list[FakeSTTStream] = []

    async def open(self, language: str) -> FakeSTTStream:
        if self.streams and self._fail_reopens:
            self._fail_reopens -= 1
            raise ConnectionError("speech recogniser unavailable")
        stream = FakeSTTStream([], **self._options)
        stream._transcripts = self._transcripts  # shared: a reopened stream carries on
        stream.languages.append(language)
        self.streams.append(stream)
        return stream


# --- TTS ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class TTSAudio:
    pcm: bytes


@dataclass(frozen=True)
class SegmentDone:
    pass


TTSEvent = TTSAudio | SegmentDone


class TTSStream(Protocol):
    sample_rate: int

    async def speak(self, text: str) -> None: ...

    def events(self) -> AsyncIterator[TTSEvent]: ...

    async def close(self) -> None: ...


class TextToSpeech(Protocol):
    async def open(self, language: str, sample_rate: int) -> TTSStream: ...


class FakeTTSStream:
    """`seconds_per_char` of tone per character, in 20 ms chunks, after `first_audio_delay`."""

    def __init__(
        self,
        language: str,
        sample_rate: int,
        *,
        seconds_per_char: float = 0.005,
        first_audio_delay: float = 0.0,
    ) -> None:
        self.language = language
        self.sample_rate = sample_rate
        self._per_char = seconds_per_char
        self._delay = first_audio_delay
        self._events: asyncio.Queue[TTSEvent | None] = asyncio.Queue()
        self.spoken: list[str] = []
        self.closed = False

    async def speak(self, text: str) -> None:
        if self.closed:
            return
        self.spoken.append(text)
        if self._delay:
            await asyncio.sleep(self._delay)
        audio = tone(len(text) * self._per_char, self.sample_rate)
        size = 2 * self.sample_rate // 50  # 20 ms
        for i in range(0, len(audio), size):
            await self._events.put(TTSAudio(audio[i : i + size]))
        await self._events.put(SegmentDone())

    async def events(self) -> AsyncIterator[TTSEvent]:
        while (event := await self._events.get()) is not None:
            yield event

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            await self._events.put(None)


class FakeTTS:
    """`fail_opens`: how many opens fail before one succeeds (M12 fault injection)."""

    def __init__(self, *, fail_opens: int = 0, **options) -> None:
        self._options = options
        self.fail_opens = fail_opens
        self.failed_opens = 0
        self.streams: list[FakeTTSStream] = []

    async def open(self, language: str, sample_rate: int) -> FakeTTSStream:
        if self.fail_opens:
            self.fail_opens -= 1
            self.failed_opens += 1
            raise ConnectionError("speech service unavailable")
        stream = FakeTTSStream(language, sample_rate, **self._options)
        self.streams.append(stream)
        return stream
