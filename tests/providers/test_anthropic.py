"""AnthropicLLM against its contract note, with a mocked HTTP transport."""

import json

import httpx
import pytest

from app.agent.llm import Message, Reply, ToolCall, ToolCalls, ToolSpec
from app.agent.providers.anthropic import AnthropicLLM
from app.agent.providers.common import ProviderError

TOOL = ToolSpec(
    "find_products",
    "Find products.",
    {"type": "object", "properties": {"text": {"type": "string"}}},
)


def _llm(handler) -> AnthropicLLM:
    return AnthropicLLM(
        api_key="ak-secret",
        model="claude-haiku-5-5",
        version="2026-10-21",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_request_uses_top_level_system_and_grouped_tool_results():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200, json={"content": [{"type": "text", "text": "Ji."}], "stop_reason": "end_turn"}
        )

    messages = [
        Message("system", "Rules."),
        Message("system", "State."),
        Message("user", "hello"),
        Message(
            "assistant",
            "",
            tool_calls=(
                ToolCall("t1", "find_products", {"text": "a"}),
                ToolCall("t2", "find_products", {"text": "b"}),
            ),
        ),
        Message("tool", "r1", tool_call_id="t1"),
        Message("tool", "r2", tool_call_id="t2"),
    ]
    assert _llm(handler).next_step(messages, [TOOL]) == Reply("Ji.")
    body, headers = seen["body"], seen["headers"]
    assert seen["url"] == "https://api.anthropic.com/v1/messages"
    assert headers["x-api-key"] == "ak-secret" and headers["anthropic-version"] == "2026-10-21"
    assert body["system"] == "Rules.\n\nState."
    assert all(m["role"] != "system" for m in body["messages"])
    assert body["max_tokens"] == 1024
    assert body["messages"][1] == {
        "role": "assistant",
        "content": [
            {"type": "tool_use", "id": "t1", "name": "find_products", "input": {"text": "a"}},
            {"type": "tool_use", "id": "t2", "name": "find_products", "input": {"text": "b"}},
        ],
    }
    # Both results in ONE user message.
    assert body["messages"][2] == {
        "role": "user",
        "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "r1"},
            {"type": "tool_result", "tool_use_id": "t2", "content": "r2"},
        ],
    }
    assert body["tools"] == [
        {"name": "find_products", "description": "Find products.", "input_schema": TOOL.parameters}
    ]


def test_tool_use_blocks_become_tool_calls():
    body = {
        "stop_reason": "tool_use",
        "content": [
            {"type": "text", "text": "Let me check."},
            {"type": "tool_use", "id": "toolu_01", "name": "find_products", "input": {"text": "x"}},
        ],
    }
    step = _llm(lambda request: httpx.Response(200, json=body)).next_step(
        [Message("user", "x")], [TOOL]
    )
    assert step == ToolCalls((ToolCall("toolu_01", "find_products", {"text": "x"}),))


@pytest.mark.parametrize(("status", "retryable"), [(401, False), (429, True), (529, True)])
def test_documented_error_shape(status, retryable):
    body = {
        "type": "error",
        "error": {"type": "x_error", "message": "denied"},
        "request_id": "req_1",
    }
    llm = _llm(lambda request: httpx.Response(status, json=body))
    with pytest.raises(ProviderError) as exc:
        llm.next_step([Message("user", "x")], [])
    assert exc.value.retryable is retryable and "denied" in str(exc.value)
    assert "ak-secret" not in str(exc.value) and "ak-secret" not in repr(llm)


def test_gateway_options_bearer_no_thinking_and_cached_policy_block():
    """AICredits: Bearer auth; thinking off; the first system message (the fixed policy) is the
    cache breakpoint and the per-turn state stays after it, uncached."""
    seen = {}

    def handler(request):
        seen["headers"] = request.headers
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Ji."}]})

    llm = AnthropicLLM(
        api_key="ac-secret",
        model="anthropic/claude-haiku-5.5",
        version="2026-10-21",
        base_url="https://api.aicredits.in",
        name="aicredits",
        auth="bearer",
        thinking="disabled",
        cache_instructions=True,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    messages = [Message("system", "Policy."), Message("system", "State."), Message("user", "hi")]
    assert llm.next_step(messages, [TOOL]) == Reply("Ji.")
    headers, body = seen["headers"], seen["body"]
    assert headers["authorization"] == "Bearer ac-secret" and "x-api-key" not in headers
    assert body["thinking"] == {"type": "disabled"}
    assert body["system"] == [
        {"type": "text", "text": "Policy.", "cache_control": {"type": "ephemeral"}},
        {"type": "text", "text": "State."},
    ]


def test_thinking_blocks_in_a_reply_are_ignored():
    body = {"content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": "Ji."}]}
    step = _llm(lambda request: httpx.Response(200, json=body)).next_step(
        [Message("user", "x")], []
    )
    assert step == Reply("Ji.")


def test_errors_name_the_gateway_and_never_the_key():
    llm = AnthropicLLM(
        api_key="ac-secret",
        model="m",
        version="v",
        name="aicredits",
        auth="bearer",
        client=httpx.Client(
            transport=httpx.MockTransport(
                lambda r: httpx.Response(402, json={"error": {"message": "low balance"}})
            )
        ),
    )
    with pytest.raises(ProviderError) as exc:
        llm.next_step([Message("user", "x")], [])
    assert str(exc.value).startswith("aicredits returned HTTP 402") and "ac-secret" not in str(
        exc.value
    )
