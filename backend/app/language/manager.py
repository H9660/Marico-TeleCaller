"""The LanguageManager's switching policy: pure, one retailer turn at a time (ADR-015).

Signals, in order:
1. An explicit request for a language switches at once ("English mein baat karo").
2. Speech-recognition language metadata, when it is confident.
3. The deterministic text signal (detect.py).
4. A model, only for a turn the text signal cannot settle (ambiguous or code-mixed) and only
   when a change of language is possible. It is optional; without it such a turn is neutral.

The agent model may also report an explicit request the word lists missed ("I can only speak
Hindi", in any language or script), through the switch_language tool (`request`, source
MODEL; ADR-015 amendment, 2026-12-09). It switches at once, like any explicit request.

An implicit change needs SWITCH_AFTER_TURNS consecutive turns in the new language. A turn in
the current language, or one mixing languages, breaks the run; a turn with no signal ("ok",
"12") leaves it as it is. A language that cannot be spoken (plan D-8) is never switched to.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum

from app.language.codes import CODE_LANGUAGES, FALLBACK_LANGUAGE, SPOKEN
from app.language.detect import CONFIDENT, Detection, detect_text, explicit_request

SWITCH_AFTER_TURNS = 2
ASR_CONFIDENT = 0.8

# (text, candidate languages) -> a detection, or None if the model gave no usable answer.
Classifier = Callable[[str, tuple[str, ...]], Detection | None]


class Reason(StrEnum):
    EXPLICIT = "EXPLICIT"  # the retailer asked for the language
    IMPLICIT = "IMPLICIT"  # the retailer kept speaking it
    CHOICE = "CHOICE"  # the answer to "Hindi or English?" (plan D-8)
    FOLLOWED = "FOLLOWED"  # the agent model replied in the language the retailer used


class Source(StrEnum):
    REQUEST = "REQUEST"
    ASR = "ASR"
    TEXT = "TEXT"
    MODEL = "MODEL"


@dataclass(frozen=True)
class SpeechLanguage:
    """Language metadata from speech recognition, e.g. ("hi-IN", 0.93)."""

    code: str
    confidence: float

    @property
    def language(self) -> str | None:
        return CODE_LANGUAGES.get(self.code.split("-")[0].lower())


@dataclass(frozen=True)
class LanguageState:
    preferred: str  # the workbook's preferred language
    current: str  # the language the agent speaks now
    previous: str | None = None
    detected: str | None = None  # the last language detected with confidence
    confidence: float = 0.0
    streak_language: str | None = None  # a language heard in consecutive turns, not yet used
    streak: int = 0
    awaiting_choice: bool = False  # D-8: asked "Hindi or English?" and not yet answered


@dataclass(frozen=True)
class Decision:
    state: LanguageState
    changed_from: str | None = None  # set when the language changed in this turn
    reason: Reason | None = None  # set when the language changed or was chosen
    source: Source | None = None
    unsupported: str | None = None  # a language asked for or heard that cannot be spoken
    heard: str | None = None  # the language detected in this turn's words (turn log)
    heard_confidence: float | None = None


def initial_state(preferred: str) -> LanguageState:
    if preferred in SPOKEN:
        return LanguageState(preferred=preferred, current=preferred)
    return LanguageState(preferred=preferred, current=FALLBACK_LANGUAGE, awaiting_choice=True)


def _settle(state: LanguageState, language: str, reason: Reason, source: Source) -> Decision:
    changed = language != state.current
    settled = replace(
        state,
        current=language,
        previous=state.current if changed else state.previous,
        streak_language=None,
        streak=0,
        awaiting_choice=False,
    )
    if not changed and reason != Reason.CHOICE:
        return Decision(settled, source=source)
    return Decision(
        settled, changed_from=state.current if changed else None, reason=reason, source=source
    )


def _detect(
    state: LanguageState, text: str, speech: SpeechLanguage | None, classify: Classifier | None
) -> tuple[Detection, Source]:
    if speech is not None and speech.confidence >= ASR_CONFIDENT and speech.language:
        return Detection(speech.language, speech.confidence, (speech.language,)), Source.ASR
    detection = detect_text(text)
    if detection.language is not None or not detection.candidates:
        return detection, Source.TEXT
    if not detection.mixed:  # one script, two languages (Hindi/Marathi, Bengali/Assamese)
        for known in (state.current, state.preferred):
            if known in detection.candidates:
                return Detection(known, detection.confidence, detection.candidates), Source.TEXT
    if detection.candidates[0] == state.current or classify is None:
        return detection, Source.TEXT  # no change is possible, or no model to ask
    judged = classify(text, detection.candidates)
    if (
        judged is not None
        and judged.language in detection.candidates
        and judged.confidence >= CONFIDENT
    ):
        return judged, Source.MODEL
    return detection, Source.TEXT


def request(state: LanguageState, language: str, source: Source) -> Decision:
    """The retailer asked for `language`: switch at once if it can be spoken."""
    if language not in SPOKEN:
        return Decision(state, source=source, unsupported=language)
    reason = Reason.CHOICE if state.awaiting_choice else Reason.EXPLICIT
    return _settle(state, language, reason, source)


def observe(
    state: LanguageState,
    text: str,
    *,
    speech: SpeechLanguage | None = None,
    classify: Classifier | None = None,
    implicit: bool = True,
) -> Decision:
    """The language state after one retailer turn. With `implicit=False` (the agent model
    picks each reply's language, `follow`), a new language heard is recorded but not
    switched to here; explicit requests and the D-8 choice still are."""
    requested = explicit_request(text)
    if requested is not None:
        return replace(request(state, requested, Source.REQUEST), heard=requested)

    detection, source = _detect(state, text, speech, classify)
    language = detection.language
    heard = (language, round(detection.confidence, 3)) if language else (None, None)

    def done(decision: Decision) -> Decision:
        return replace(decision, heard=heard[0], heard_confidence=heard[1])

    if language is None:  # a mixed turn breaks a run; a turn with no signal does not
        kept = replace(state, streak_language=None, streak=0) if detection.mixed else state
        return done(Decision(kept, source=source))

    state = replace(state, detected=language, confidence=round(detection.confidence, 3))
    if language not in SPOKEN:
        cleared = replace(state, streak_language=None, streak=0)
        return done(Decision(cleared, source=source, unsupported=language))
    if state.awaiting_choice:
        return done(_settle(state, language, Reason.CHOICE, source))
    if language == state.current:
        return done(Decision(replace(state, streak_language=None, streak=0), source=source))
    if not implicit:
        return done(Decision(state, source=source))
    streak = state.streak + 1 if state.streak_language == language else 1
    if streak >= SWITCH_AFTER_TURNS:
        return done(_settle(state, language, Reason.IMPLICIT, source))
    run = replace(state, streak_language=language, streak=streak)
    return done(Decision(run, source=source))


def follow(state: LanguageState, language: str) -> Decision:
    """The agent model replied in `language`, the one the retailer used (its reply marker).
    It switches at once if the language can be spoken; anything else changes nothing."""
    if language not in SPOKEN or language == state.current or state.awaiting_choice:
        return Decision(state, source=Source.MODEL)
    return _settle(state, language, Reason.FOLLOWED, Source.MODEL)
