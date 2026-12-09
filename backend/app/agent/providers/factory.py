"""Build the agent's brain from settings (ADR-019). Misconfiguration fails loudly at startup."""

from app.agent.llm import LLM, NullLLM
from app.agent.providers.anthropic import AnthropicLLM
from app.agent.providers.claude_code import ClaudeCodeLLM
from app.agent.providers.openai_compatible import OpenAICompatibleLLM
from app.core.config import Settings

GEMINI_OPENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
OPENAI_BASE_URL = "https://api.openai.com/v1"
AICREDITS_BASE_URL = "https://api.aicredits.in"  # its /v1/messages: aicredits.in/docs/messages-api


class BrainConfigError(ValueError):
    """The selected brain is missing a required setting. The message never contains a key."""


def _secret(value) -> str | None:
    return value.get_secret_value() if value is not None else None


def build_llm(settings: Settings) -> LLM:
    if settings.brain == "none":
        return NullLLM()

    if settings.brain == "slm":
        if not settings.slm_base_url or not settings.slm_model:
            raise BrainConfigError("BRAIN=slm needs SLM_BASE_URL and SLM_MODEL")
        return OpenAICompatibleLLM(
            name="slm",
            base_url=settings.slm_base_url,
            api_key=_secret(settings.slm_api_key) or "not-set",  # some servers need any value
            model=settings.slm_model,
            max_output_tokens=settings.llm_max_output_tokens,
            max_tokens_field="max_tokens",
            send_tool_choice=settings.slm_send_tool_choice,
            timeout_seconds=settings.llm_request_timeout_seconds,
        )

    if not settings.llm_model:
        raise BrainConfigError("BRAIN=llm needs LLM_MODEL")
    provider = settings.llm_provider
    if provider == "gemini":
        key = _secret(settings.gemini_api_key)
        if not key:
            raise BrainConfigError("LLM_PROVIDER=gemini needs GEMINI_API_KEY")
        return OpenAICompatibleLLM(
            name="gemini",
            base_url=settings.llm_base_url or GEMINI_OPENAI_BASE_URL,
            api_key=key,
            model=settings.llm_model,
            max_output_tokens=settings.llm_max_output_tokens,
            max_tokens_field="max_tokens",
            timeout_seconds=settings.llm_request_timeout_seconds,
        )
    if provider == "openai":
        key = _secret(settings.openai_api_key)
        if not key:
            raise BrainConfigError("LLM_PROVIDER=openai needs OPENAI_API_KEY")
        return OpenAICompatibleLLM(
            name="openai",
            base_url=settings.llm_base_url or OPENAI_BASE_URL,
            api_key=key,
            model=settings.llm_model,
            max_output_tokens=settings.llm_max_output_tokens,
            max_tokens_field="max_completion_tokens",  # max_tokens is deprecated on OpenAI
            timeout_seconds=settings.llm_request_timeout_seconds,
        )
    if provider == "aicredits":
        key = _secret(settings.aicredits_api_key)
        if not key:
            raise BrainConfigError("LLM_PROVIDER=aicredits needs AICREDITS_API_KEY")
        # The Anthropic Messages format: its prompt caching and thinking switch work (measured
        # 2026-12-09); the OpenAI format cached nothing (docs/integrations/aicredits.md).
        return AnthropicLLM(
            name="aicredits",
            api_key=key,
            model=settings.llm_model,  # e.g. anthropic/claude-haiku-5.5
            version=settings.anthropic_version,
            base_url=settings.llm_base_url or AICREDITS_BASE_URL,
            max_output_tokens=settings.llm_max_output_tokens,
            timeout_seconds=settings.llm_request_timeout_seconds,
            auth="bearer",  # the only scheme its docs name
            thinking=settings.llm_thinking,
            cache_instructions=settings.llm_prompt_cache,
        )
    if provider == "claude_code":  # developer testing on the host only (ADR-019 amendment)
        return ClaudeCodeLLM(
            model=settings.llm_model,
            effort=settings.claude_code_effort,
            command=settings.claude_code_command,
            timeout_seconds=settings.llm_request_timeout_seconds,
        )
    key = _secret(settings.anthropic_api_key)
    if not key:
        raise BrainConfigError("LLM_PROVIDER=anthropic needs ANTHROPIC_API_KEY")
    return AnthropicLLM(
        api_key=key,
        model=settings.llm_model,
        version=settings.anthropic_version,
        base_url=settings.llm_base_url or "https://api.anthropic.com",
        max_output_tokens=settings.llm_max_output_tokens,
        timeout_seconds=settings.llm_request_timeout_seconds,
        thinking=settings.llm_thinking,
        cache_instructions=settings.llm_prompt_cache,
    )
