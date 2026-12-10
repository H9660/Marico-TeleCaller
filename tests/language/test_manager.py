"""M10: the LanguageManager's switching policy (manager.py), with synthetic ASR metadata.

Pure, no database. The plan's acceptance cases come first.
"""

import pytest

from app.language.detect import Detection
from app.language.manager import (
    ASR_CONFIDENT,
    SWITCH_AFTER_TURNS,
    Reason,
    Source,
    SpeechLanguage,
    initial_state,
    observe,
    request,
)

HINDI = initial_state("Hindi")


def hi(confidence: float = 0.95) -> SpeechLanguage:
    return SpeechLanguage("hi-IN", confidence)


def en(confidence: float = 0.92) -> SpeechLanguage:
    return SpeechLanguage("en-IN", confidence)


class Recorder:
    """A classifier that records its calls and answers as told."""

    def __init__(self, answer: Detection | None) -> None:
        self.answer = answer
        self.calls: list[tuple[str, tuple[str, ...]]] = []

    def __call__(self, text: str, candidates: tuple[str, ...]) -> Detection | None:
        self.calls.append((text, candidates))
        return self.answer


# --- plan acceptance ----------------------------------------------------------------------


def test_one_english_word_in_hindi_speech_does_not_switch():
    decision = observe(HINDI, "हाँ जी, दस पीस भेज दो please", speech=hi())
    assert decision.state.current == "Hindi" and decision.reason is None


def test_two_consecutive_english_turns_switch():
    assert SWITCH_AFTER_TURNS == 2
    first = observe(HINDI, "Can you tell me the price of that?", speech=en())
    assert first.state.current == "Hindi" and first.reason is None
    assert first.state.streak_language == "English" and first.state.streak == 1
    second = observe(first.state, "I need ten of them for the shop.", speech=en())
    assert second.state.current == "English"
    assert (second.changed_from, second.reason, second.source) == (
        "Hindi",
        Reason.IMPLICIT,
        Source.ASR,
    )
    assert second.state.previous == "Hindi" and second.state.streak == 0


def test_an_explicit_request_switches_immediately():
    decision = observe(HINDI, "English mein baat karo", speech=hi())
    assert decision.state.current == "English"
    assert (decision.reason, decision.source) == (Reason.EXPLICIT, Source.REQUEST)


# --- runs, breaks and neutral turns -------------------------------------------------------


def test_a_turn_in_the_current_language_breaks_the_run():
    first = observe(HINDI, "x", speech=en())
    back = observe(first.state, "x", speech=hi())
    again = observe(back.state, "x", speech=en())
    assert again.state.current == "Hindi" and again.state.streak == 1


def test_a_turn_without_signal_keeps_the_run():
    first = observe(HINDI, "Can you tell me the price of that?")
    neutral = observe(first.state, "ok")
    second = observe(neutral.state, "I need ten of them for the shop.")
    assert neutral.state.streak == 1
    assert second.state.current == "English" and second.source == Source.TEXT


def test_a_code_mixed_turn_does_not_switch_and_breaks_the_run():
    first = observe(HINDI, "Can you tell me the price of that?")
    mixed = observe(first.state, "please send it, aur saffola bhi bhej do jaldi")
    assert mixed.state.current == "Hindi" and mixed.state.streak == 0


def test_low_confidence_asr_falls_back_to_the_text():
    low = en(ASR_CONFIDENT - 0.1)
    decision = observe(HINDI, "Haan ji, das piece bhej do", speech=low)
    assert decision.source == Source.TEXT and decision.state.detected == "Hindi"


def test_an_unknown_asr_language_code_falls_back_to_the_text():
    decision = observe(HINDI, "Haan ji, das piece bhej do", speech=SpeechLanguage("pa-IN", 0.99))
    assert decision.source == Source.TEXT


def test_asr_codes_map_to_workbook_languages():
    assert SpeechLanguage("or-IN", 0.9).language == "Odia"  # STT says or-IN (S2)
    assert SpeechLanguage("hi", 0.9).language == "Hindi"
    assert SpeechLanguage("xx-IN", 0.9).language is None


def test_asking_for_the_current_language_changes_nothing():
    decision = observe(HINDI, "Hindi mein hi bolo")
    assert decision.state.current == "Hindi" and decision.reason is None


# --- languages that cannot be spoken (D-8) ------------------------------------------------


def test_a_request_for_a_language_that_cannot_be_spoken_does_not_switch():
    decision = observe(HINDI, "Assamese mein bolo")
    assert decision.state.current == "Hindi"
    assert decision.unsupported == "Assamese" and decision.reason is None


def test_speech_in_a_language_that_cannot_be_spoken_does_not_switch():
    state = HINDI
    for _ in range(3):
        decision = observe(state, "x", speech=SpeechLanguage("as-IN", 0.95))
        state = decision.state
    assert state.current == "Hindi" and decision.unsupported == "Assamese"


def test_an_assamese_retailer_is_greeted_in_hindi_and_asked_to_choose():
    state = initial_state("Assamese")
    assert (state.current, state.awaiting_choice) == ("Hindi", True)


@pytest.mark.parametrize(
    ("answer", "chosen", "changed_from"),
    [
        ("English please", "English", "Hindi"),
        ("Haan ji, Hindi theek hai", "Hindi", None),
        ("Haan ji, aap boliye", "Hindi", None),  # answers in Hindi: Hindi is fine
    ],
)
def test_the_answer_to_hindi_or_english_is_recorded(answer, chosen, changed_from):
    decision = observe(initial_state("Assamese"), answer)
    assert decision.state.current == chosen and not decision.state.awaiting_choice
    assert decision.reason == Reason.CHOICE and decision.changed_from == changed_from


def test_an_assamese_answer_keeps_the_question_open():
    decision = observe(initial_state("Assamese"), "আমাৰ দহটা লাগে")
    assert decision.state.awaiting_choice and decision.unsupported == "Assamese"


# --- ambiguity and the model fallback -----------------------------------------------------


def test_ambiguous_devanagari_stays_in_the_current_language():
    marathi = initial_state("Marathi")
    recorder = Recorder(Detection("Hindi", 0.99))
    decision = observe(marathi, "दस पीस", classify=recorder)
    assert decision.state.detected == "Marathi" and recorder.calls == []


def test_ambiguous_script_is_resolved_by_the_preferred_language():
    state = observe(initial_state("Bengali"), "English mein baat karo").state
    first = observe(state, "আমার দশটা লাগবে")
    assert first.state.detected == "Bengali" and first.state.streak == 1


def test_the_model_is_not_asked_when_no_change_is_possible():
    recorder = Recorder(Detection("English", 0.99))
    observe(HINDI, "haan ji bhej do please, aur jaldi, thank you", classify=recorder)
    assert recorder.calls == []  # mixed, but Hindi leads: Hindi stays either way


def test_the_model_settles_a_mixed_turn_but_never_switches_alone():
    english_led = "please send it today, aur bhej do"
    recorder = Recorder(Detection("English", 0.9))
    first = observe(HINDI, english_led, classify=recorder)
    assert recorder.calls and set(recorder.calls[0][1]) == {"English", "Hindi"}
    assert first.state.current == "Hindi" and first.source == Source.MODEL
    second = observe(first.state, english_led, classify=recorder)
    assert second.state.current == "English" and second.reason == Reason.IMPLICIT


@pytest.mark.parametrize(
    "answer",
    [None, Detection("English", 0.5), Detection("Tamil", 0.99)],  # none, unsure, not offered
)
def test_an_unusable_model_answer_is_no_signal(answer):
    decision = observe(HINDI, "please send it today, aur bhej do", classify=Recorder(answer))
    assert decision.state.current == "Hindi" and decision.source == Source.TEXT
    assert decision.state.streak == 0


def test_without_a_model_an_ambiguous_turn_is_no_signal():
    decision = observe(HINDI, "please send it today, aur bhej do")
    assert decision.state.current == "Hindi" and decision.state.streak == 0


# --- property: never a language that cannot be spoken -------------------------------------

SEQUENCE_TURNS = [
    ("x", SpeechLanguage("as-IN", 0.99)),
    ("Assamese mein bolo", None),
    ("English please", None),
    ("x", en()),
    ("x", hi()),
    ("ok", None),
    ("আমাৰ দহটা লাগে", None),
    ("please send it, aur saffola bhi bhej do jaldi", None),
]


@pytest.mark.parametrize("preferred", ["Hindi", "Assamese", "Tamil", "English"])
def test_every_sequence_of_turns_stays_in_a_spoken_language(preferred):
    """All ordered pairs and triples of the sample turns, from each starting language."""
    from itertools import product

    from app.language.codes import SPOKEN

    for sequence in product(SEQUENCE_TURNS, repeat=3):
        state = initial_state(preferred)
        for text, speech in sequence:
            state = observe(state, text, speech=speech).state
            assert state.current in SPOKEN


def test_a_request_reported_by_the_model_switches_at_once():
    """ADR-015 amendment (2026-12-09): the agent model reports a request the word lists
    missed; it switches immediately, like any explicit request."""
    gujarati = initial_state("Gujarati")
    decision = request(gujarati, "Hindi", Source.MODEL)
    assert decision.state.current == "Hindi" and decision.state.previous == "Gujarati"
    assert decision.reason == Reason.EXPLICIT and decision.source == Source.MODEL


def test_a_model_request_answers_the_hindi_or_english_question():
    awaiting = initial_state("Assamese")
    decision = request(awaiting, "English", Source.MODEL)
    assert decision.state.current == "English" and decision.reason == Reason.CHOICE
    assert decision.state.awaiting_choice is False


def test_a_model_request_for_a_language_that_cannot_be_spoken_changes_nothing():
    decision = request(HINDI, "Assamese", Source.MODEL)
    assert decision.state == HINDI and decision.unsupported == "Assamese"
    assert decision.reason is None


# --- the language follows the agent model (ADR-015 amendment, 2026-12-10) ------------------


def test_without_implicit_switching_a_new_language_is_recorded_not_switched_to():
    from app.language.manager import observe as observe_turn

    first = observe_turn(HINDI, "Can you tell me the price?", speech=en(), implicit=False)
    second = observe_turn(first.state, "I need ten of them.", speech=en(), implicit=False)
    assert second.state.current == "Hindi" and second.reason is None
    assert second.state.detected == "English" and second.state.streak == 0
    asked = observe_turn(second.state, "Let us talk in English please", implicit=False)
    assert asked.state.current == "English" and asked.reason == Reason.EXPLICIT


def test_following_the_model_switches_at_once():
    from app.language.manager import follow

    decision = follow(HINDI, "English")
    assert decision.state.current == "English" and decision.state.previous == "Hindi"
    assert (decision.changed_from, decision.reason, decision.source) == (
        "Hindi",
        Reason.FOLLOWED,
        Source.MODEL,
    )
    back = follow(decision.state, "Hindi")
    assert back.state.current == "Hindi" and back.reason == Reason.FOLLOWED


def test_following_the_model_never_moves_to_a_language_that_cannot_be_spoken():
    from app.language.manager import follow

    assert follow(HINDI, "Assamese").state == HINDI  # no voice for it (plan D-8)
    assert follow(HINDI, "Klingon").state == HINDI
    assert follow(HINDI, "Hindi").reason is None
    choosing = initial_state("Assamese")  # asked "Hindi or English?": the answer decides
    assert follow(choosing, "Tamil").state == choosing
