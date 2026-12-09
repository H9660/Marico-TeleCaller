"""Brain selection (ADR-019) and portable tool schemas."""

import json

import pytest

from app.agent.llm import Message, NullLLM
from app.agent.providers.anthropic import AnthropicLLM
from app.agent.providers.common import portable_schema
from app.agent.providers.factory import BrainConfigError, build_llm
from app.agent.providers.openai_compatible import OpenAICompatibleLLM
from app.agent.tools import tool_specs
from app.core.config import Settings


def _settings(**values) -> Settings:
    # _env_file=None: these tests must not read the developer's .env
    return Settings(_env_file=None, **values)


def test_no_brain_means_the_null_model():
    assert isinstance(build_llm(_settings(brain="none")), NullLLM)


def test_gemini_uses_the_documented_compatibility_endpoint():
    llm = build_llm(
        _settings(
            brain="llm", llm_provider="gemini", llm_model="gemini-3.8-flash", gemini_api_key="g-key"
        )
    )
    assert isinstance(llm, OpenAICompatibleLLM) and llm.name == "gemini"
    assert "generativelanguage.googleapis.com/v1beta/openai/chat/completions" in repr(llm)
    assert "g-key" not in repr(llm)


def test_openai_and_anthropic_are_selectable():
    openai = build_llm(
        _settings(brain="llm", llm_provider="openai", llm_model="m", openai_api_key="o")
    )
    anthropic = build_llm(
        _settings(brain="llm", llm_provider="anthropic", llm_model="m", anthropic_api_key="a")
    )
    assert isinstance(openai, OpenAICompatibleLLM) and openai.name == "openai"
    assert isinstance(anthropic, AnthropicLLM)


def test_aicredits_uses_its_messages_endpoint_with_bearer_cache_and_no_thinking():
    llm = build_llm(
        _settings(
            brain="llm",
            llm_provider="aicredits",
            llm_model="anthropic/claude-haiku-5.5",
            aicredits_api_key="ac-key",
        )
    )
    assert isinstance(llm, AnthropicLLM) and llm.name == "aicredits"
    assert "https://api.aicredits.in/v1/messages" in repr(llm)
    assert "ac-key" not in repr(llm)
    body = llm.build_request([Message("system", "Rules."), Message("user", "hi")], [])
    assert body["thinking"] == {"type": "disabled"}
    assert body["system"] == [
        {"type": "text", "text": "Rules.", "cache_control": {"type": "ephemeral"}}
    ]


def test_thinking_and_caching_can_be_turned_back_on_and_off():
    llm = build_llm(
        _settings(
            brain="llm",
            llm_provider="anthropic",
            llm_model="claude-opus-5-5",
            anthropic_api_key="a",
            llm_thinking="default",
            llm_prompt_cache=False,
        )
    )
    body = llm.build_request([Message("system", "Rules."), Message("user", "hi")], [])
    assert "thinking" not in body and body["system"] == "Rules."


def test_slm_uses_the_configured_server():
    llm = build_llm(
        _settings(
            brain="slm",
            slm_base_url="https://t.trycloudflare.com/v1",
            slm_model="qwen",
            slm_send_tool_choice=False,
        )
    )
    assert isinstance(llm, OpenAICompatibleLLM) and llm.name == "slm"
    assert "t.trycloudflare.com/v1/chat/completions" in repr(llm)


@pytest.mark.parametrize(
    "values",
    [
        dict(brain="llm", llm_provider="gemini", llm_model="m"),  # no key
        dict(brain="llm", llm_provider="gemini", gemini_api_key="k"),  # no model
        dict(brain="llm", llm_provider="openai", llm_model="m"),
        dict(brain="llm", llm_provider="anthropic", llm_model="m"),
        dict(brain="llm", llm_provider="aicredits", llm_model="m"),
        dict(brain="slm", slm_model="m"),  # no URL
        dict(brain="slm", slm_base_url="https://x/v1"),  # no model
    ],
)
def test_missing_settings_fail_loudly(values):
    with pytest.raises(BrainConfigError):
        build_llm(_settings(**values))


def test_every_tool_schema_is_portable():
    for spec in tool_specs():
        text = json.dumps(spec.parameters)
        assert "$ref" not in text and "$defs" not in text and "anyOf" not in text, spec.name
        assert '"title"' not in text and spec.parameters["type"] == "object", spec.name


def test_enum_definitions_are_inlined():
    spec = next(s for s in tool_specs() if s.name == "report_sentiment")
    trigger = spec.parameters["properties"]["trigger"]
    assert "CROSS_SELL" in trigger["enum"]


def test_portable_schema_flattens_optional_and_keeps_constraints():
    schema = {
        "title": "X",
        "type": "object",
        "properties": {
            "qty": {
                "anyOf": [{"type": "integer", "minimum": 1}, {"type": "null"}],
                "default": None,
                "title": "Qty",
            }
        },
        "$defs": {},
    }
    assert portable_schema(schema) == {
        "type": "object",
        "properties": {"qty": {"type": "integer", "minimum": 1}},
    }
