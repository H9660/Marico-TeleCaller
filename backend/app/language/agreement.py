"""Does the agent model's reply language agree with the language the retailer spoke?

When the language follows the model (ADR-015 amendments), the model marks each reply with its
language. It can be wrong: it may read "I know Bengali" said in Gujarati as a request for
Bengali, or keep its own earlier language. The speech recogniser heard the words, so when the
two disagree the backend asks the model to say the same thing again in the heard language.
Pure: no database, no model.
"""

from dataclasses import dataclass

from app.language.codes import SPOKEN

# Shorter utterances ("haan", "ok", "haan haan") are too thin to override the model: the
# recogniser is often confident about one word and wrong.
MIN_WORDS = 3


@dataclass(frozen=True)
class Heard:
    """What was detected in the retailer's words this turn."""

    language: str | None
    source: str | None  # REQUEST | ASR | TEXT | MODEL
    words: int  # words in the utterance


def language_to_reply_in(
    heard: Heard,
    *,
    marked: str | None,
    call_language: str,
    asked_for_language: bool,
) -> str | None:
    """The language the reply should have been in, or None when it is fine as it is.

    `marked` is the language the model marked its reply with (None: it gave none), and
    `call_language` the language the call was in before this reply. A retailer who asked for a
    language is never second-guessed.
    """
    if asked_for_language or heard.source == "REQUEST":
        return None
    if heard.language is None or heard.language not in SPOKEN or heard.words < MIN_WORDS:
        return None
    replied_in = marked or call_language
    return heard.language if replied_in != heard.language else None
