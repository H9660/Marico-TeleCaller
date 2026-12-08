"""Workbook language names -> internal ISO 639-1 codes.

The workbook value (e.g. "Hindi") stays verbatim everywhere else (owner decision C-2);
codes are used only inside the language module and provider adapters, which map them to
provider-specific codes.
"""

LANGUAGE_CODES: dict[str, str] = {
    "English": "en",
    "Hindi": "hi",
    "Tamil": "ta",
    "Gujarati": "gu",
    "Marathi": "mr",
    "Telugu": "te",
    "Kannada": "kn",
    "Malayalam": "ml",
    "Bengali": "bn",
    "Odia": "or",
    "Assamese": "as",
}


CODE_LANGUAGES: dict[str, str] = {code: name for name, code in LANGUAGE_CODES.items()}

# Languages the agent can hold a call in: speech recognition and speech output both exist
# (S2, plan D-8). Assamese is recognised but cannot be spoken.
SPOKEN: frozenset[str] = frozenset(LANGUAGE_CODES) - {"Assamese"}

# D-8: a retailer whose language cannot be spoken is greeted in Hindi and offered Hindi or
# English; their answer is recorded.
FALLBACK_LANGUAGE = "Hindi"
FALLBACK_CHOICES = ("Hindi", "English")


class UnknownLanguageError(ValueError):
    pass


def to_language_code(name: str) -> str:
    try:
        return LANGUAGE_CODES[name.strip()]
    except KeyError:
        raise UnknownLanguageError(f"no language code for {name!r}") from None
