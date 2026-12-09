"""Retailer sentiment: deterministic signals and the per-call tracker (ADR-018, FR-19).

Pure logic. The tracker never changes order state (ADR-018). Levels rise at once and fall
only after several calm turns. Selling stays paused for the rest of the call once it is
paused, even if the level drops back to CALM.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from enum import IntEnum, StrEnum
from functools import lru_cache
from pathlib import Path

LEXICON_PATH = Path(__file__).with_name("sentiment_lexicon.json")
CALM_TURNS_TO_STEP_DOWN = 2  # configurable calibration value (ADR-018 open item)
_TOKEN = re.compile(r"[a-zऀ-ॿ]+")
# Devanagari spelling variants that speech-to-text produces interchangeably (M11): the nukta is
# dropped (ज़ -> ज), chandrabindu becomes anusvara (हाँ -> हां), and the danda ends a word.
_DEVANAGARI_FOLD = str.maketrans({"़": None, "ँ": "ं", "।": " ", "॥": " "})


class Level(IntEnum):
    CALM = 0
    IRRITATED = 1
    ANGRY = 2
    ABUSIVE = 3


class SignalSource(StrEnum):
    DETERMINISTIC = "DETERMINISTIC"
    MODEL = "MODEL"


class Trigger(StrEnum):
    CROSS_SELL = "CROSS_SELL"
    REPEATED_QUESTION = "REPEATED_QUESTION"
    CALL_TIMING = "CALL_TIMING"
    PREVIOUS_ORDER = "PREVIOUS_ORDER"
    PRICE = "PRICE"
    OTHER = "OTHER"


@dataclass(frozen=True)
class Lexicon:
    irritation: tuple[str, ...]
    anger: tuple[str, ...]
    abuse: tuple[str, ...]
    refusal: tuple[str, ...]
    affirmative: tuple[str, ...]
    annoyed_markers: tuple[str, ...]
    positive_guards: tuple[str, ...]
    apology: tuple[str, ...]
    identity_confirmation: tuple[str, ...] = ()
    identity_denial: tuple[str, ...] = ()


def _phrases(values) -> tuple[str, ...]:
    return tuple(" ".join(_tokens(v)) for v in values)


def _tokens(text: str) -> list[str]:
    folded = unicodedata.normalize("NFD", text.lower()).translate(_DEVANAGARI_FOLD)
    return _TOKEN.findall(folded)


@lru_cache
def load_lexicon(path: Path = LEXICON_PATH) -> Lexicon:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return Lexicon(
        irritation=_phrases(raw["irritation"]),
        anger=_phrases(raw["anger"]),
        abuse=_phrases(raw["abuse"]),
        refusal=_phrases(raw["refusal"]),
        affirmative=_phrases(raw["affirmative"]),
        annoyed_markers=_phrases(raw["annoyed_affirmative_markers"]),
        positive_guards=_phrases(raw["positive_guards"]),
        apology=_phrases(raw["apology_markers"]),
        identity_confirmation=_phrases(raw["identity_confirmation"]),
        identity_denial=_phrases(raw["identity_denial"]),
    )


def _contains(tokens: str, phrases: tuple[str, ...]) -> list[str]:
    padded = f" {tokens} "
    return [p for p in phrases if f" {p} " in padded]


@dataclass(frozen=True)
class Signals:
    """What a single utterance tells us. Only categories are kept, never the words."""

    irritation: bool = False
    anger: bool = False
    abuse: bool = False
    refusal: bool = False
    affirmative: bool = False
    annoyed_affirmative: bool = False
    apology: bool = False
    # Identity check before any personal disclosure (plan A-5, CS15). Not sentiment.
    identity_confirmed: bool = False
    identity_denied: bool = False

    @property
    def level(self) -> Level:
        if self.abuse:
            return Level.ABUSIVE
        if self.anger:
            return Level.ANGRY
        if self.irritation:
            return Level.IRRITATED
        return Level.CALM

    @property
    def categories(self) -> list[str]:
        return [name for name in ("irritation", "anger", "abuse", "refusal") if getattr(self, name)]


def detect_signals(utterance: str, lexicon: Lexicon | None = None) -> Signals:
    lex = lexicon or load_lexicon()
    tokens = " ".join(_tokens(utterance))
    if not tokens:
        return Signals()
    irritation = bool(_contains(tokens, lex.irritation))
    anger = bool(_contains(tokens, lex.anger))
    abuse = bool(_contains(tokens, lex.abuse))
    affirmative = bool(_contains(tokens, lex.affirmative))
    annoyed = bool(_contains(tokens, lex.annoyed_markers))
    return Signals(
        irritation=irritation,
        anger=anger,
        abuse=abuse,
        refusal=bool(_contains(tokens, lex.refusal)),
        affirmative=affirmative,
        # An affirmative that comes with irritation is an annoyed yes, not a confirmation.
        annoyed_affirmative=affirmative and (annoyed or irritation or anger or abuse),
        apology=bool(_contains(tokens, lex.apology)),
        identity_confirmed=affirmative or bool(_contains(tokens, lex.identity_confirmation)),
        identity_denied=bool(_contains(tokens, lex.identity_denial)),
    )


def is_apology(text: str, lexicon: Lexicon | None = None) -> bool:
    lex = lexicon or load_lexicon()
    return bool(_contains(" ".join(_tokens(text)), lex.apology))


@dataclass
class SentimentState:
    level: Level = Level.CALM
    calm_streak: int = 0
    selling_paused: bool = False
    apology_given: bool = False
    refusals_by_sku: dict[str, int] = field(default_factory=dict)
    interruptions: int = 0


@dataclass(frozen=True)
class SentimentChange:
    previous: Level
    current: Level
    source: SignalSource
    categories: tuple[str, ...]
    stepped_down: bool = False


def _step_down(level: Level) -> Level:
    return Level(max(level - 1, Level.CALM)) if level != Level.ABUSIVE else level


class SentimentTracker:
    """Holds the call's sentiment. Rises at once; falls only after calm turns (ADR-018)."""

    def __init__(
        self,
        state: SentimentState | None = None,
        calm_turns_to_step_down: int = CALM_TURNS_TO_STEP_DOWN,
    ) -> None:
        self.state = state or SentimentState()
        self.calm_turns_to_step_down = calm_turns_to_step_down

    def _raise_to(
        self, candidate: Level, source: SignalSource, categories: tuple[str, ...]
    ) -> SentimentChange:
        previous = self.state.level
        if candidate > previous:
            self.state.level = candidate
        if self.state.level >= Level.IRRITATED:
            self.state.selling_paused = True  # sticky for the rest of the call
        return SentimentChange(previous, self.state.level, source, categories)

    def observe_retailer_turn(
        self, signals: Signals, *, refused_skus: tuple[str, ...] = (), interrupted: bool = False
    ) -> list[SentimentChange]:
        """Deterministic signals from one retailer utterance."""
        changes: list[SentimentChange] = []
        for sku in refused_skus:
            self.state.refusals_by_sku[sku] = self.state.refusals_by_sku.get(sku, 0) + 1
            if self.state.refusals_by_sku[sku] >= 2:  # the same suggestion refused twice
                changes.append(
                    self._raise_to(
                        Level.IRRITATED, SignalSource.DETERMINISTIC, ("REPEATED_REFUSAL",)
                    )
                )
        if interrupted:
            self.state.interruptions += 1
            if self.state.interruptions >= 3:
                changes.append(
                    self._raise_to(Level.IRRITATED, SignalSource.DETERMINISTIC, ("INTERRUPTIONS",))
                )
        if signals.level > Level.CALM:
            changes.append(
                self._raise_to(signals.level, SignalSource.DETERMINISTIC, tuple(signals.categories))
            )
            self.state.calm_streak = 0
        elif interrupted:  # talking over the agent is not a calm turn
            self.state.calm_streak = 0
        elif not signals.refusal:  # a cooperative turn (including a plain yes) is calm
            changes.extend(self._calm_turn())
        return changes

    def _calm_turn(self) -> list[SentimentChange]:
        self.state.calm_streak += 1
        if self.state.calm_streak >= self.calm_turns_to_step_down and self.state.level > Level.CALM:
            previous = self.state.level
            self.state.level = _step_down(self.state.level)
            self.state.calm_streak = 0
            return [
                SentimentChange(
                    previous,
                    self.state.level,
                    SignalSource.DETERMINISTIC,
                    ("CALM_TURNS",),
                    stepped_down=True,
                )
            ]
        return []

    def observe_model_report(
        self, level: Level, categories: tuple[str, ...] = ()
    ) -> SentimentChange:
        """The model's judgement. It can raise the level; it cannot lower it (ADR-018)."""
        return self._raise_to(level, SignalSource.MODEL, categories or ("MODEL_JUDGEMENT",))

    def apology_due(self) -> bool:
        return self.state.level == Level.ANGRY and not self.state.apology_given

    def options_due(self) -> bool:
        """Anger has persisted after the apology: offer a person (FR-15)."""
        return self.state.level >= Level.ANGRY and self.state.apology_given

    def record_apology(self) -> None:
        self.state.apology_given = True
