"""The Voice Gateway: one live voice call (plan M11, ADR-012/013/017, NFR-01/02/05).

    transport -> [input buffer, rate conversion] -> streaming STT
    STT final transcript -> conversation (the Agent Orchestrator) -> reply sentences
    reply sentences -> streaming TTS -> [rate conversion] -> transport

- **Turns:** the STT's VAD ends the retailer's turn; the final transcript starts a reply.
- **Barge-in:** speech starting while a reply is being prepared or spoken clears the
  transport's playback and closes the TTS stream (Sarvam has no cancel message). A reply being
  prepared still finishes in the orchestrator, because its business state is committed
  (ADR-013), but none of it is spoken.
- **What was heard:** each sentence is flushed separately, so its audio length is known; with
  the transport's playback position the gateway reports which sentences were played in full.
  A sentence cut off part-way counts as not heard. The orchestrator records only the heard
  text (ADR-013).
- **Timing (NFR-02):** every turn reports its stages to `on_timing`. No text is in it.

Nothing here knows the transport's wire format or the providers' protocols.
"""

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from app.voice.audio import duration, resample
from app.voice.speech import (
    SegmentDone,
    SpeechEnded,
    SpeechStarted,
    SpeechToText,
    STTStream,
    TextToSpeech,
    Transcript,
    TTSAudio,
    TTSStream,
)
from app.voice.transport import AudioIn, Hangup, Transport

log = logging.getLogger(__name__)

INPUT_FRAME_MS = 100  # Sarvam STT: ~100 ms frames advised, over 500 ms rejected
HEARD_TOLERANCE_S = 0.05  # a sentence counts as heard if at most this much was left unplayed
# When the agent ends the call, the connection stays open this long after the goodbye has been
# sent, so the audio still buffered on the retailer's side plays out instead of being cut off.
END_TAIL_S = 1.0
STT_REOPENS = 2  # a speech recogniser stream that drops is reopened this often per call (M12)
TTS_OPEN_ATTEMPTS = 2  # opening a speech stream for a reply is tried this often (M12)

# --- the conversation the gateway serves --------------------------------------------------


@dataclass
class AgentReply:
    """One agent turn, as the gateway sees it. `segments` yields speakable sentences; the
    fields after it are complete once the segments are exhausted (a streamed reply)."""

    turn_no: int
    language: str  # workbook name: the reply's language and the next turn's
    segments: AsyncIterator[str]
    ended: bool = False  # the agent ended the call with this turn
    model_ms: int | None = None
    tool_ms: int | None = None


class ConversationPort(Protocol):
    async def open(self) -> AgentReply: ...

    async def respond(self, utterance: str, transcript: Transcript) -> AgentReply: ...

    async def interrupted(self, turn_no: int, heard_text: str) -> None: ...

    async def disconnected(self) -> None: ...


@dataclass
class TurnTiming:
    """Milliseconds per stage of one turn (NFR-02). None where a stage did not happen."""

    turn_no: int | None = None
    opening: bool = False
    stt_final_ms: int | None = None  # retailer stopped speaking -> final transcript
    reply_first_ms: int | None = None  # final transcript -> first sentence of the reply
    model_ms: int | None = None
    tool_ms: int | None = None
    tts_first_audio_ms: int | None = None  # first sentence sent -> first audio back
    first_audio_out_ms: int | None = None  # retailer stopped speaking -> first audio sent out
    interrupted: bool = False
    barge_in_stop_ms: int | None = None  # retailer started speaking -> playback cleared
    sentences: int = 0
    sentences_heard: int = 0


# --- sentence splitting -------------------------------------------------------------------

_SENTENCE_END = re.compile(r"(?<=[.!?।॥])\s+")
MIN_SENTENCE_CHARS = 12  # shorter pieces ride with the next sentence


def split_sentences(text: str) -> list[str]:
    pieces = [p.strip() for p in _SENTENCE_END.split(text.strip()) if p.strip()]
    sentences: list[str] = []
    carry = ""
    for piece in pieces:
        carry = f"{carry} {piece}".strip()
        if len(carry) >= MIN_SENTENCE_CHARS:
            sentences.append(carry)
            carry = ""
    if carry:
        if sentences:
            sentences[-1] = f"{sentences[-1]} {carry}"
        else:
            sentences.append(carry)
    return sentences


async def segments_of(text: str) -> AsyncIterator[str]:
    for sentence in split_sentences(text):
        yield sentence


# --- one reply being spoken ---------------------------------------------------------------


@dataclass
class _Speaking:
    timing: TurnTiming
    started: float  # the moment the reply was asked for (or the retailer's speech end)
    tts: TTSStream | None = None
    played_from: float | None = None  # transport playback position when this reply began
    sentences: list[str] = field(default_factory=list)
    audio_s: list[float] = field(default_factory=list)  # audio length per completed sentence
    pending_s: float = 0.0  # audio of the sentence still being received
    interrupted: bool = False
    played_at_interrupt: float | None = None
    caught_up: asyncio.Event = field(default_factory=asyncio.Event)

    def heard(self) -> list[str]:
        played = self.played_at_interrupt
        if played is None:
            return list(self.sentences)
        heard, end = [], 0.0
        for sentence, seconds in zip(self.sentences, self.audio_s, strict=False):
            end += seconds
            if end <= played + HEARD_TOLERANCE_S:
                heard.append(sentence)
            else:
                break
        return heard


class VoiceSession:
    def __init__(
        self,
        transport: Transport,
        stt: SpeechToText,
        tts: TextToSpeech,
        conversation: ConversationPort,
        *,
        language: str,
        on_timing: Callable[[TurnTiming], Awaitable[None] | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        input_frame_ms: int = INPUT_FRAME_MS,
        end_tail_s: float = END_TAIL_S,
    ) -> None:
        self.transport = transport
        self.stt = stt
        self.tts = tts
        self.conversation = conversation
        self.language = language
        self.state = "LISTENING"  # LISTENING | PROCESSING | SPEAKING
        self._on_timing = on_timing
        self._clock = clock
        self._frame_ms = input_frame_ms
        self._end_tail_s = end_tail_s
        self._stream: STTStream | None = None
        self._reply: asyncio.Task | None = None
        self._current: _Speaking | None = None
        self._speech_ended_at: float | None = None
        self._ended = asyncio.Event()
        self.timings: list[TurnTiming] = []
        self.speech_starts: list[float] = []  # when the recogniser heard speech begin
        self._closing: set[asyncio.Task] = set()
        self._stopping = False  # the call is closing: a recogniser that ends is not reopened
        self._failed = asyncio.Event()  # the recogniser could not be reopened: end the call
        self._last_final: str | None = None  # duplicate final transcripts are dropped (M12)
        self._speech_since_final = True

    # --- lifecycle ---
    async def run(self) -> None:
        """Serve the call until the retailer hangs up or the agent ends it."""
        self._stream = await self.stt.open(self.language)
        audio = asyncio.create_task(self._pump_audio())
        events = asyncio.create_task(self._pump_stt())
        self._start_reply(self.conversation.open, opening=True, started=self._clock())
        ended = asyncio.create_task(self._ended.wait())
        failed = asyncio.create_task(self._failed.wait())
        await asyncio.wait({audio, ended, failed}, return_when=asyncio.FIRST_COMPLETED)
        if self._ended.is_set() and not audio.done():  # the agent ended it: let the goodbye land
            await asyncio.wait({audio}, timeout=self._end_tail_s)
        await self._interrupt(self._clock(), clear=False)  # stop speaking on hang-up
        for task in (audio, ended, failed):
            task.cancel()
        if self._reply is not None:  # let a running turn finish: its state is committed
            with contextlib.suppress(Exception):
                await self._reply
        if not self._ended.is_set():  # the line dropped or the retailer hung up (M12)
            try:
                await self.conversation.disconnected()
            except Exception:
                log.exception("voice_disconnect_record_failed")
        self._stopping = True
        await self._stream.close()
        if self._closing:
            await asyncio.wait(self._closing, timeout=2)
        events.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await events
        await self.transport.close()

    # --- audio in ---
    async def _pump_audio(self) -> None:
        rate = self._stream.sample_rate
        frame = 2 * rate * self._frame_ms // 1000
        buffer = b""
        async for event in self.transport.events():
            if isinstance(event, Hangup):
                break
            if isinstance(event, AudioIn):
                buffer += resample(event.pcm, self.transport.input_rate, rate)
                while len(buffer) >= frame:
                    await self._stream.send(buffer[:frame])  # the current stream, if reopened
                    buffer = buffer[frame:]

    async def _pump_stt(self) -> None:
        reopens = 0
        while True:
            try:
                async for event in self._stream.events():
                    await self._on_stt_event(event)
            except Exception:
                log.exception("voice_stt_stream_failed")
            if self._stopping:
                return
            # The recogniser stopped while the call is live: reopen it, or end the call rather
            # than leave the retailer talking to a deaf line (M12).
            if reopens >= STT_REOPENS or not await self._reopen_stt():
                log.error("voice_stt_unavailable", extra={"reopens": reopens})
                self._failed.set()
                return
            reopens += 1

    async def _reopen_stt(self) -> bool:
        old = self._stream
        try:
            self._stream = await self.stt.open(self.language)
        except Exception:
            log.exception("voice_stt_reopen_failed")
            return False
        with contextlib.suppress(Exception):
            await old.close()
        log.warning("voice_stt_reopened")
        return True

    async def _on_stt_event(self, event) -> None:
        if isinstance(event, SpeechStarted):
            self.speech_starts.append(event.at)
            self._speech_since_final = True
            await self._interrupt(event.at)
        elif isinstance(event, SpeechEnded):
            self._speech_ended_at = event.at
        elif isinstance(event, Transcript) and event.final and event.text.strip():
            text = event.text.strip()
            # A recogniser may send the same final twice; a real repeat follows new speech.
            if text == self._last_final and not self._speech_since_final:
                log.warning("voice_duplicate_final_dropped")
                return
            self._last_final, self._speech_since_final = text, False
            started = self._speech_ended_at or event.at
            timing = TurnTiming(stt_final_ms=_ms(event.at - started))
            self._speech_ended_at = None
            self._start_reply(
                lambda e=event, t=text: self.conversation.respond(t, e),
                started=started,
                timing=timing,
                asked_at=event.at,
            )

    # --- replies ---
    def _start_reply(
        self,
        make_reply: Callable[[], Awaitable[AgentReply]],
        *,
        started: float,
        opening: bool = False,
        timing: TurnTiming | None = None,
        asked_at: float | None = None,
    ) -> None:
        timing = timing or TurnTiming()
        timing.opening = opening
        speaking = _Speaking(timing=timing, started=started)
        previous = self._reply
        self._current = speaking
        self._reply = asyncio.create_task(
            self._run_reply(previous, make_reply, speaking, asked_at or started)
        )

    async def _run_reply(self, previous, make_reply, speaking: _Speaking, asked_at: float) -> None:
        if previous is not None:  # turns run one after another
            with contextlib.suppress(Exception):
                await previous
        self.state = "PROCESSING"
        try:
            reply = await make_reply()
        except Exception:
            log.exception("voice_reply_failed")
            self.state = "LISTENING"
            return
        timing = speaking.timing
        timing.turn_no = reply.turn_no
        if reply.language != self.language:
            self.language = reply.language
            await self._stream.set_language(reply.language)
        try:
            await self._speak(reply, speaking, asked_at)
        finally:
            if speaking.tts is not None:
                await speaking.tts.close()
        timing.model_ms, timing.tool_ms = reply.model_ms, reply.tool_ms
        timing.sentences = len(speaking.sentences)
        heard = speaking.heard()
        timing.sentences_heard = len(heard)
        if speaking.interrupted:
            timing.interrupted = True
            await self.conversation.interrupted(reply.turn_no, " ".join(heard))
        if self._current is speaking:
            self._current = None
            self.state = "LISTENING"
        self.timings.append(timing)
        if self._on_timing is not None:
            result = self._on_timing(timing)
            if asyncio.iscoroutine(result):
                await result
        if reply.ended:  # the conversation is over in the backend, heard in full or not
            self._ended.set()

    async def _speak(self, reply: AgentReply, speaking: _Speaking, asked_at: float) -> None:
        timing = speaking.timing
        receiver: asyncio.Task | None = None
        async for sentence in reply.segments:  # drained in full, even after an interruption
            if speaking.interrupted:
                continue
            now = self._clock()
            if receiver is None:
                timing.reply_first_ms = _ms(now - asked_at)
                speaking.tts = await self._open_tts(reply.language)
                speaking.played_from = self.transport.played_seconds()
                if speaking.tts is None:  # no voice: nothing of this reply is heard (M12)
                    self._lose_reply(speaking)
                    continue
                receiver = asyncio.create_task(self._receive(speaking, now))
            speaking.sentences.append(sentence)
            speaking.caught_up.clear()
            self.state = "SPEAKING"
            try:
                await speaking.tts.speak(sentence)
            except Exception:
                log.exception("voice_tts_speak_failed")
                self._lose_reply(speaking)
        if receiver is None:
            return
        await speaking.caught_up.wait()  # every sentence's audio is out (or interrupted)
        receiver.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await receiver
        padding = 0.0
        if not speaking.interrupted:
            padding = await self.transport.flush()
        # The reply is over when the speech and the padding that completes its last chunk have
        # all been played, so the turn is never recorded while audio is still playing.
        total = sum(speaking.audio_s) + padding
        while not speaking.interrupted:  # wait until the retailer has heard it all
            if self.transport.played_seconds() - speaking.played_from >= total - 0.001:
                break
            await asyncio.sleep(0.02)

    async def _open_tts(self, language: str) -> TTSStream | None:
        for attempt in range(1, TTS_OPEN_ATTEMPTS + 1):
            try:
                return await self.tts.open(language, self.transport.output_rate)
            except Exception:
                log.exception("voice_tts_open_failed", extra={"attempt": attempt})
        return None

    def _lose_reply(self, speaking: _Speaking) -> None:
        """The voice failed mid-reply: what was not played counts as not heard (ADR-013), so a
        read-back the retailer never heard cannot be confirmed."""
        if speaking.interrupted:
            return
        speaking.interrupted = True
        played = 0.0
        if speaking.played_from is not None:
            played = self.transport.played_seconds() - speaking.played_from
        speaking.played_at_interrupt = played
        speaking.caught_up.set()

    async def _receive(self, speaking: _Speaking, first_sent_at: float) -> None:
        """Moves TTS audio to the transport and notes each sentence's audio length."""
        try:
            await self._receive_audio(speaking, first_sent_at)
        except Exception:
            log.exception("voice_tts_stream_failed")
            self._lose_reply(speaking)
        speaking.caught_up.set()  # the stream ended: nothing more will come

    async def _receive_audio(self, speaking: _Speaking, first_sent_at: float) -> None:
        timing = speaking.timing
        tts = speaking.tts
        async for event in tts.events():
            if speaking.interrupted:
                break
            if isinstance(event, TTSAudio):
                if timing.tts_first_audio_ms is None:
                    now = self._clock()
                    timing.tts_first_audio_ms = _ms(now - first_sent_at)
                    timing.first_audio_out_ms = _ms(now - speaking.started)
                speaking.pending_s += duration(event.pcm, tts.sample_rate)
                await self.transport.send_audio(
                    resample(event.pcm, tts.sample_rate, self.transport.output_rate)
                )
            elif isinstance(event, SegmentDone):
                speaking.audio_s.append(speaking.pending_s)
                speaking.pending_s = 0.0
                if len(speaking.audio_s) >= len(speaking.sentences):
                    speaking.caught_up.set()

    # --- barge-in ---
    async def _interrupt(self, at: float, *, clear: bool = True) -> None:
        speaking = self._current
        if speaking is None or speaking.interrupted:
            return
        speaking.interrupted = True
        if speaking.played_from is not None:
            speaking.played_at_interrupt = self.transport.played_seconds() - speaking.played_from
        else:
            speaking.played_at_interrupt = 0.0
        if clear:
            await self.transport.clear()
        speaking.timing.barge_in_stop_ms = _ms(self._clock() - at)
        speaking.caught_up.set()
        if speaking.tts is not None:
            # Closing the TTS socket is the cancel; its closing handshake must not hold up
            # the call, so it finishes in the background.
            task = asyncio.create_task(speaking.tts.close())
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)
        self._current = None
        self.state = "LISTENING"


def _ms(seconds: float) -> int:
    return int(round(seconds * 1000))
