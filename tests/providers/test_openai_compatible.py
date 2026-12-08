"""OpenAICompatibleLLM against its contract note, with a mocked HTTP transport."""

import json

import httpx
import pytest

from app.agent.llm import LLMError, LLMTimeout, Message, Reply, ToolCall, ToolCalls, ToolSpec
from app.agent.providers.common import MALFORMED_ARGUMENTS_KEY, ProviderError
from app.agent.providers.openai_compatible import OpenAICompatibleLLM

TOOL = ToolSpec(
    "find_products",
    "Find products.",
    {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
)


def _llm(handler, **kwargs) -> OpenAICompatibleLLM:
    params = dict(
        name="gemini",
        base_url="https://example.test/v1beta/openai/",
        api_key="sk-secret",
        model="test-model",
    )
    params.update(kwargs)
    return OpenAICompatibleLLM(
        client=httpx.Client(transport=httpx.MockTransport(handler)), **params
    )


def _reply(body: dict, status: int = 200):
    return lambda request: httpx.Response(status, json=body)


def test_request_follows_the_documented_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "Ji."}}]})

    llm = _llm(handler)
    messages = [
        Message("system", "Rule one."),
        Message("system", "State: CALM."),
        Message("user", "Parachute 500 ml"),
        Message(
            "assistant",
            "",
            tool_calls=(ToolCall("c1", "find_products", {"text": "Parachute 500 ml"}),),
        ),
        Message("tool", '{"ok": true}', tool_call_id="c1"),
    ]
    assert llm.next_step(messages, [TOOL]) == Reply("Ji.")

    body = seen["body"]
    assert seen["url"] == "https://example.test/v1beta/openai/chat/completions"
    assert seen["auth"] == "Bearer sk-secret"
    assert body["model"] == "test-model" and body["max_tokens"] == 1024
    # System messages are merged into one, first.
    assert body["messages"][0] == {"role": "system", "content": "Rule one.\n\nState: CALM."}
    assert body["messages"][1] == {"role": "user", "content": "Parachute 500 ml"}
    assistant = body["messages"][2]
    assert assistant["role"] == "assistant" and "content" not in assistant
    assert assistant["tool_calls"] == [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "find_products", "arguments": '{"text": "Parachute 500 ml"}'},
        }
    ]
    assert body["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'}
    assert body["tools"] == [
        {
            "type": "function",
            "function": {
                "name": "find_products",
                "description": "Find products.",
                "parameters": TOOL.parameters,
            },
        }
    ]
    assert body["tool_choice"] == "auto"


def test_tool_choice_can_be_omitted_for_servers_without_it():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    _llm(handler, send_tool_choice=False).next_step([Message("user", "hi")], [TOOL])
    assert "tool_choice" not in seen["body"]


def test_openai_uses_max_completion_tokens():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    _llm(handler, max_tokens_field="max_completion_tokens").next_step([Message("user", "hi")], [])
    assert "max_completion_tokens" in seen["body"] and "max_tokens" not in seen["body"]
    assert "tools" not in seen["body"]


def test_tool_calls_are_parsed_with_json_string_arguments():
    body = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_abc",
                            "type": "function",
                            "function": {
                                "name": "find_products",
                                "arguments": '{\n"text": "Parachute"\n}',
                            },
                        },
                    ],
                },
            }
        ]
    }
    step = _llm(_reply(body)).next_step([Message("user", "x")], [TOOL])
    assert step == ToolCalls((ToolCall("call_abc", "find_products", {"text": "Parachute"}),))


@pytest.mark.parametrize("arguments", ["{not json", "[1, 2]", "42"])
def test_malformed_arguments_become_a_rejectable_call(arguments):
    body = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "id": "c",
                            "type": "function",
                            "function": {"name": "find_products", "arguments": arguments},
                        }
                    ]
                }
            }
        ]
    }
    step = _llm(_reply(body)).next_step([Message("user", "x")], [TOOL])
    assert step.calls[0].arguments == {MALFORMED_ARGUMENTS_KEY: True}


def test_missing_call_id_gets_a_stable_one():
    body = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "type": "function",
                            "function": {"name": "find_products", "arguments": "{}"},
                        }
                    ]
                }
            }
        ]
    }
    assert _llm(_reply(body)).next_step([Message("user", "x")], [TOOL]).calls[0].id == "call_0"


@pytest.mark.parametrize(
    ("status", "retryable"),
    [(400, False), (401, False), (403, False), (429, True), (500, True), (503, True)],
)
def test_errors_are_classified_and_never_leak_the_key(status, retryable):
    llm = _llm(_reply({"error": {"message": "nope"}}, status))
    with pytest.raises(ProviderError) as exc:
        llm.next_step([Message("user", "x")], [])
    assert exc.value.status == status and exc.value.retryable is retryable
    assert "nope" in str(exc.value)
    assert "sk-secret" not in str(exc.value) and "sk-secret" not in repr(llm)


def test_non_json_error_body_still_gives_a_clean_error():
    llm = _llm(lambda request: httpx.Response(502, text="<html>bad gateway</html>"))
    with pytest.raises(ProviderError) as exc:
        llm.next_step([Message("user", "x")], [])
    assert exc.value.status == 502


def test_timeout_and_transport_errors():
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LLMTimeout):
        _llm(timeout).next_step([Message("user", "x")], [])
    with pytest.raises(LLMError):
        _llm(refused).next_step([Message("user", "x")], [])


def test_response_without_choices_is_an_error():
    with pytest.raises(LLMError):
        _llm(_reply({"unexpected": True})).next_step([Message("user", "x")], [])


def test_provider_fields_on_a_tool_call_are_echoed_back_unchanged():
    """Gemini requires its thought signature back on the next request (HTTP 400 otherwise,
    observed live). The adapter keeps unknown call fields opaque and returns them verbatim."""
    first = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "extra_content": {"google": {"thought_signature": "opaque-signature"}},
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "find_products", "arguments": '{"text": "x"}'},
                        }
                    ]
                }
            }
        ]
    }
    sent = {}

    def handler(request):
        body = json.loads(request.content)
        if "messages" in body and len(body["messages"]) > 2:
            sent["body"] = body
            return httpx.Response(200, json={"choices": [{"message": {"content": "Ji."}}]})
        return httpx.Response(200, json=first)

    llm = _llm(handler)
    step = llm.next_step([Message("user", "x")], [TOOL])
    assert step.calls[0].provider_data == {
        "extra_content": {"google": {"thought_signature": "opaque-signature"}}
    }
    llm.next_step(
        [
            Message("user", "x"),
            Message("assistant", "", tool_calls=step.calls),
            Message("tool", "{}", tool_call_id="call_1"),
        ],
        [TOOL],
    )
    echoed = sent["body"]["messages"][1]["tool_calls"][0]
    assert echoed["extra_content"] == {"google": {"thought_signature": "opaque-signature"}}
    assert echoed["id"] == "call_1" and echoed["function"]["name"] == "find_products"
