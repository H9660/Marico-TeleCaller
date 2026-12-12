"""Language DTOs: what other modules get back from the language service."""

from pydantic import BaseModel, ConfigDict


class LanguageView(BaseModel):
    model_config = ConfigDict(frozen=True)

    preferred: str  # workbook value
    current: str  # the language the agent speaks now (the LLM prompt and the TTS voice)
    previous: str | None
    detected: str | None
    confidence: float
    awaiting_choice: bool  # D-8: "Hindi or English?" asked and not yet answered


class LanguageTurn(BaseModel):
    """The language decision for one retailer turn."""

    model_config = ConfigDict(frozen=True)

    language: LanguageView
    changed_from: str | None = None
    reason: str | None = None  # EXPLICIT | IMPLICIT | CHOICE when changed or chosen
    source: str | None = None  # REQUEST | ASR | TEXT | MODEL
    unsupported: str | None = None  # asked for or heard, but cannot be spoken
    heard: str | None = None  # the language detected in this turn's words (None: no signal)
    heard_confidence: float | None = None


class LanguageEventView(BaseModel):
    model_config = ConfigDict(frozen=True)

    turn_no: int
    from_language: str
    to_language: str
    reason: str
    source: str
