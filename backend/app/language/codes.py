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


class UnknownLanguageError(ValueError):
    pass


def to_language_code(name: str) -> str:
    try:
        return LANGUAGE_CODES[name.strip()]
    except KeyError:
        raise UnknownLanguageError(f"no language code for {name!r}") from None
