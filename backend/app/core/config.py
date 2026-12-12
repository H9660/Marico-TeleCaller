"""Application settings, read from environment variables (and an optional .env file).

Secrets (provider API keys) are only ever read from the environment, never committed
(NFR-28). Every tunable business value lives here so it can change without code edits.
"""

from functools import lru_cache
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = Field(default="local", description="local | test | demo | production")
    log_level: str = "INFO"
    # Cost estimates for reports (M14), in INR, labelled as estimates. Unset: no cost is shown.
    # Voice calls: per minute of connected call (telephony + speech to text) and per agent turn
    # (text to speech + model). Text calls have no speech or telephony: per agent turn (model).
    cost_per_call_minute_inr: float | None = Field(default=None, ge=0)
    cost_per_agent_turn_inr: float | None = Field(default=None, ge=0)
    cost_per_text_turn_inr: float | None = Field(default=None, ge=0)

    @field_validator(
        "cost_per_call_minute_inr",
        "cost_per_agent_turn_inr",
        "cost_per_text_turn_inr",
        mode="before",
    )
    @classmethod
    def _blank_is_unset(cls, value):
        # Docker Compose passes an unset rate as an empty string.
        return None if isinstance(value, str) and not value.strip() else value

    # Orders whose submission went unanswered are retried with their own key this often
    # (M12); 0 turns the background retry off (tests use the endpoint instead).
    submission_retry_seconds: float = Field(default=60.0, ge=0)

    database_url: str = "postgresql+psycopg://marico:marico@localhost:5432/marico"

    # All calling windows, callbacks and "today" are evaluated in this time zone (plan A-1).
    business_timezone: str = "Asia/Kolkata"

    # ADR-003 / architecture 4.1: at most 3 attempts per retailer, configurable.
    max_call_attempts: int = Field(default=3, ge=1)

    # --- The agent's brain (ADR-019) -------------------------------------------------------
    # "llm": an API model chosen by LLM_PROVIDER. "slm": a self-hosted OpenAI-compatible server.
    # "none": no model; every turn gets the controlled fallback. The whole pipeline uses one.
    brain: Literal["none", "llm", "slm"] = "none"
    # The agent model picks each reply's language from the retailer's last message and marks
    # it ([lang: English]); the call follows it at once (ADR-015 amendment, 2026-12-10).
    # False: the LanguageManager's rules decide, and an implicit change needs two turns.
    language_follows_model: bool = False
    # A live log of the language decided on every turn (language names only, never what was
    # said): one line per turn, appended to this file. Empty: off. E.g. logs/log.txt.
    language_log_file: str | None = None
    # "claude_code": the local `claude -p` CLI (docs/integrations/claude-code.md). Developer
    # testing on the host only: not for the demo or production (ADR-019 amendment).
    # "aicredits": a prepaid INR gateway to Claude and others, OpenAI format
    # (docs/integrations/aicredits.md). Requests pass through a third party.
    llm_provider: Literal["gemini", "openai", "anthropic", "claude_code", "aicredits"] = "gemini"
    llm_model: str | None = None
    llm_base_url: str | None = None  # override the provider's documented base URL
    gemini_api_key: SecretStr | None = None
    openai_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    aicredits_api_key: SecretStr | None = None
    anthropic_version: str = "2026-10-21"  # as in Anthropic's documented examples
    claude_code_command: str = "claude"  # the CLI on PATH
    claude_code_effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    slm_base_url: str | None = None  # e.g. https://<tunnel>.trycloudflare.com/v1
    slm_model: str | None = None
    slm_api_key: SecretStr | None = None
    slm_send_tool_choice: bool = True  # Ollama does not support tool_choice: set false
    # Anthropic-format providers (anthropic, aicredits). Thinking off: Claude Haiku 5.5 thinks by
    # default, which costs time and tokens, and its blocks would have to be sent back with tool
    # results. Use "default" for models that reject it (Claude Opus 5.5, Claude Sonnet 5.5).
    llm_thinking: Literal["default", "disabled"] = "disabled"
    llm_prompt_cache: bool = True  # cache the tools and the fixed policy (prefix caching)
    llm_max_output_tokens: int = Field(default=1024, ge=16)
    llm_request_timeout_seconds: float = Field(default=20.0, gt=0)

    # --- Voice (M11, ADR-017/020) ----------------------------------------------------------
    # Phone calls (M13). The provider: twilio (the demo, ADR-017 amendment) or exotel. Without
    # its settings the phone channel is off. Keys never leave .env.
    telephony_provider: Literal["twilio", "exotel"] = "twilio"
    # Twilio (docs/integrations/twilio.md): an API key SID (SK...) with its secret, or the
    # Account SID (AC...) with the Auth Token. The Auth Token also checks Twilio's signatures.
    twilio_sid: str | None = None
    twilio_client_secret: SecretStr | None = None
    twilio_auth_token: SecretStr | None = None
    twilio_account_sid: str | None = None  # AC...; needed when twilio_sid is an API key
    twilio_from_number: str | None = None  # our Twilio number, E.164
    # Exotel (docs/integrations/exotel.md).
    exotel_api_key: SecretStr | None = None
    exotel_api_token: SecretStr | None = None
    exotel_account_sid: str | None = None
    exotel_subdomain: str = "api.exotel.com"  # or api.in.exotel.com (Mumbai), per the account
    exotel_caller_id: str | None = None  # the ExoPhone
    exotel_sample_rate: int = 8000  # 8000, 16000 or 24000 (checked below)

    @field_validator("exotel_sample_rate")
    @classmethod
    def _exotel_rate(cls, value: int) -> int:
        if value not in (8000, 16000, 24000):
            raise ValueError("EXOTEL_SAMPLE_RATE must be 8000, 16000 or 24000")
        return value

    # D-13: the only numbers that can ever be dialled, workbook retailer ID -> consenting test
    # phone, e.g. {"R002": "+9198XXXXXXXX"}. Never stored in the database or logged (NFR-32).
    # Read from PHONE_TEST_NUMBERS, or the earlier name EXOTEL_TEST_NUMBERS.
    phone_test_numbers: dict[str, SecretStr] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("PHONE_TEST_NUMBERS", "EXOTEL_TEST_NUMBERS"),
    )
    # The public https:// address of this app (e.g. a tunnel); Exotel connects to it.
    public_base_url: str | None = None
    sarvam_api_key: SecretStr | None = None
    sarvam_stt_stream_type: Literal["fast", "balanced"] = "fast"
    # codemix: English words in Latin, Indic words in native script (docs/integrations/sarvam.md)
    sarvam_stt_mode: Literal["codemix", "transcribe"] = "codemix"
    # End-of-turn silence: added straight to response time; S2 suggests 500-700 ms.
    sarvam_stt_silence_ms: int = Field(default=600, ge=200, le=2000)
    # true: STT detects the language of every utterance (language_code=auto) and reports it
    # with a confidence; the socket is never reopened on a switch. Measured on 10 languages and
    # Hinglish, 2026-12-10 (docs/integrations/sarvam.md). false: listen in the call's language.
    sarvam_stt_auto_language: bool = False
    sarvam_tts_model: str = "bulbul:v4-flash"
    # Browser WebRTC (ADR-017 amendment). A TURN relay is needed for Docker Desktop and over
    # the internet; the browser is given these to relay through (docs/integrations/webrtc.md).
    voice_turn_url: str | None = None  # e.g. turn:127.0.0.1:3478 (UDP and TCP are offered)
    voice_turn_username: str | None = None
    voice_turn_password: SecretStr | None = None
    voice_relay_only: bool = False  # force all browser media through TURN


@lru_cache
def get_settings() -> Settings:
    return Settings()
