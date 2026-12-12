"""When the model's reply language disagrees with the language the retailer spoke (pure)."""

import pytest

from app.language.agreement import MIN_WORDS, Heard, language_to_reply_in


def _heard(language="Gujarati", source="ASR", words=6) -> Heard:
    return Heard(language=language, source=source, words=words)


def _check(heard=None, *, marked="Bengali", call="Hindi", asked=False):
    return language_to_reply_in(
        heard or _heard(), marked=marked, call_language=call, asked_for_language=asked
    )


def test_a_reply_in_another_language_than_the_one_spoken_is_to_be_redone():
    """The 2026-12-12 call: Gujarati spoken, Bengali replied."""
    assert _check() == "Gujarati"


def test_a_reply_in_the_language_spoken_is_left_alone():
    assert _check(marked="Gujarati") is None


def test_an_unmarked_reply_counts_as_the_calls_language():
    assert _check(marked=None, call="Hindi") == "Gujarati"
    assert _check(marked=None, call="Gujarati") is None


def test_a_language_asked_for_is_never_second_guessed():
    assert _check(asked=True) is None
    assert _check(_heard(source="REQUEST")) is None


@pytest.mark.parametrize("words", [0, 1, MIN_WORDS - 1])
def test_a_short_utterance_is_too_thin_to_override_the_model(words):
    assert _check(_heard(words=words)) is None
    assert _check(_heard(words=MIN_WORDS)) == "Gujarati"


@pytest.mark.parametrize("language", [None, "Assamese", "Klingon"])
def test_nothing_detected_or_a_language_that_cannot_be_spoken_is_ignored(language):
    assert _check(_heard(language=language)) is None
