"""Deterministic language signals for one retailer turn (plan M10, ADR-015).

Two pure functions:
- `explicit_request(text)`: the retailer asks for a language ("English mein baat karo").
- `detect_text(text)`: which language the words are in. The script decides first; Latin text
  is told apart as Hinglish or English by common function words, and Devanagari as Hindi or
  Marathi the same way.

Product, brand and unit words are neutral: they sound the same in every language. A turn
mixing two languages with neither dominant is reported as mixed, because code-switching
inside a turn is not a change of language.
"""

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

LEXICON_PATH = Path(__file__).with_name("lexicon.json")

CONFIDENT = 0.75  # the leading language's share of the words that carry a signal
MIN_LATIN_MARKERS = 2  # fewer marker words than this in Latin text is too little to go on

# Letter runs only: digits ("500ml") are dropped. Danda (U+0964/5) separates words.
_TOKEN = re.compile(r"[a-z']+|[ऀ-ॣ०-ൿ‌‍]+")
_SCRIPTS = (
    ("Devanagari", 0x0900, 0x097F),
    ("Bengali", 0x0980, 0x09FF),
    ("Gujarati", 0x0A80, 0x0AFF),
    ("Odia", 0x0B00, 0x0B7F),
    ("Tamil", 0x0B80, 0x0BFF),
    ("Telugu", 0x0C00, 0x0C7F),
    ("Kannada", 0x0C80, 0x0CFF),
    ("Malayalam", 0x0D00, 0x0D7F),
)
# Script -> the workbook languages written in it, most common first.
SCRIPT_LANGUAGES: dict[str, tuple[str, ...]] = {
    "Devanagari": ("Hindi", "Marathi"),
    "Bengali": ("Bengali", "Assamese"),
    "Gujarati": ("Gujarati",),
    "Odia": ("Odia",),
    "Tamil": ("Tamil",),
    "Telugu": ("Telugu",),
    "Kannada": ("Kannada",),
    "Malayalam": ("Malayalam",),
}
ASSAMESE_LETTERS = frozenset("ৰৱ")  # ৰ and ৱ: Assamese letters that Bengali lacks
# English negates before the name ("not in Hindi"); Hindi and Marathi after it ("Hindi nahi").
# A bare "no" is left out: "No, Hindi mein" answers the agent, it does not negate Hindi.
NEGATIONS_BEFORE = frozenset({"not"})
NEGATIONS_AFTER = frozenset({"nahi", "nahin", "nai", "mat", "nako", "नहीं", "मत", "नको"})


@dataclass(frozen=True)
class Detection:
    """What one turn's words say about its language."""

    language: str | None  # one confident language (workbook name), else None
    confidence: float = 0.0
    candidates: tuple[str, ...] = ()  # the possible languages, most likely first
    mixed: bool = False  # two languages and neither dominates: code-switching


NO_SIGNAL = Detection(None)


@dataclass(frozen=True)
class Lexicon:
    latin: dict[str, frozenset[str]]
    devanagari: dict[str, frozenset[str]]
    neutral: frozenset[str]
    names: dict[str, str]  # alias -> workbook language
    before_name: frozenset[str]
    after_name: frozenset[str]


@lru_cache
def lexicon() -> Lexicon:
    raw = json.loads(LEXICON_PATH.read_text(encoding="utf-8"))
    return Lexicon(
        latin={lang: frozenset(words) for lang, words in raw["latin_markers"].items()},
        devanagari={lang: frozenset(words) for lang, words in raw["devanagari_markers"].items()},
        neutral=frozenset(raw["neutral"]),
        names={alias: lang for lang, aliases in raw["language_names"].items() for alias in aliases},
        before_name=frozenset(raw["request_before_name"]),
        after_name=frozenset(raw["request_after_name"]),
    )


def tokens(text: str) -> list[str]:
    return [t for t in (raw.strip("'") for raw in _TOKEN.findall(text.lower())) if t]


def _script(token: str) -> str:
    code = ord(token[0])
    for name, low, high in _SCRIPTS:
        if low <= code <= high:
            return name
    return "Latin"


def _latin(words: list[str]) -> Detection:
    lex = lexicon()
    hindi = sum(w in lex.latin["Hindi"] for w in words)
    english = sum(w in lex.latin["English"] for w in words)
    if hindi + english == 0:
        return NO_SIGNAL
    leader, top, other, second = (
        ("Hindi", hindi, "English", english)
        if hindi >= english
        else ("English", english, "Hindi", hindi)
    )
    share = top / (top + second)
    candidates = (leader, other) if second else (leader,)
    if share >= CONFIDENT and top >= MIN_LATIN_MARKERS:
        return Detection(leader, share, candidates)
    if second:
        return Detection(None, share, candidates, mixed=True)
    return NO_SIGNAL  # one marker word: too little to go on


def _indic(script: str, words: list[str], share: float) -> Detection:
    languages = SCRIPT_LANGUAGES[script]
    if len(languages) == 1:
        return Detection(languages[0], share, languages)
    if script == "Bengali":
        if any(ch in ASSAMESE_LETTERS for w in words for ch in w):
            return Detection("Assamese", share, ("Assamese",))
        return Detection(None, share, languages)  # Bengali or Assamese: ambiguous
    markers = lexicon().devanagari
    counts = {lang: sum(w in markers[lang] for w in words) for lang in languages}
    ordered = tuple(sorted(languages, key=lambda lang: counts[lang], reverse=True))
    top, second = counts[ordered[0]], counts[ordered[1]]
    if top and top / (top + second) >= CONFIDENT:
        return Detection(ordered[0], share, ordered)
    return Detection(None, share, ordered)  # Hindi or Marathi: ambiguous


def _detect_script(script: str, words: list[str], share: float) -> Detection:
    return _latin(words) if script == "Latin" else _indic(script, words, share)


def detect_text(text: str) -> Detection:
    neutral = lexicon().neutral
    by_script: dict[str, list[str]] = {}
    for word in tokens(text):
        if word not in neutral:
            by_script.setdefault(_script(word), []).append(word)
    if not by_script:
        return NO_SIGNAL
    total = sum(len(words) for words in by_script.values())
    ordered = sorted(by_script, key=lambda s: len(by_script[s]), reverse=True)
    share = len(by_script[ordered[0]]) / total
    if share >= CONFIDENT:
        return _detect_script(ordered[0], by_script[ordered[0]], share)
    # Two scripts and neither dominates, e.g. Devanagari with several English words. It is
    # code-switching only if both carry a signal; Latin words that are no marker do not.
    found = [_detect_script(s, by_script[s], len(by_script[s]) / total) for s in ordered]
    signals = [d for d in found if d.language or d.candidates]
    if not signals:
        return NO_SIGNAL
    if len(signals) == 1:
        return signals[0]
    candidates: list[str] = []
    for detection in signals:
        for lang in (detection.language,) if detection.language else detection.candidates:
            if lang not in candidates:
                candidates.append(lang)
    return Detection(None, share, tuple(candidates), mixed=bool(candidates))


def _name(word: str) -> str | None:
    names = lexicon().names
    if word in names:
        return names[word]
    for alias, lang in names.items():  # native-script names take suffixes: "தமிழ்ல"
        if not alias.isascii() and word.startswith(alias):
            return lang
    return None


def explicit_request(text: str) -> str | None:
    """The language the retailer asks for, if they ask for one; the last request wins.

    A language name counts as a request when a cue sits next to it ("in English",
    "Hindi mein", "English please") or the turn is little more than the name ("Hindi").
    A negation next to it ("Hindi mein nahi", "English nahi aati") cancels it.
    """
    lex = lexicon()
    words = tokens(text)
    requested: str | None = None
    for i, word in enumerate(words):
        language = _name(word)
        if language is None:
            continue
        before = words[i - 1] if i else None
        after = words[i + 1] if i + 1 < len(words) else None
        negated = any(w in NEGATIONS_BEFORE for w in words[max(0, i - 2) : i]) or any(
            w in NEGATIONS_AFTER for w in words[i + 1 : i + 3]
        )
        if negated:
            continue
        if before in lex.before_name or after in lex.after_name or len(words) <= 3:
            requested = language
    return requested
