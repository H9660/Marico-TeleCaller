"""OpenAI Chat Completions tool calling (docs/integrations/openai-compatible.md).

One adapter for OpenAI, Gemini (Google's OpenAI-compatibility layer) and self-hosted servers
(vLLM, Ollama, llama.cpp). Only documented fields are sent. Nothing is streamed.
"""

import json
from typing import Any

import httpx

from app.agent.llm import (
    LLMError,
    LLMStep,
    LLMTimeout,
    Message,
    Reply,
    ToolCall,
    ToolCalls,
    ToolSpec,
)
from app.agent.providers.common import (
    ProviderError,
    error_message,
    is_retryable,
    parse_arguments,
    split_system,
)


class OpenAICompatibleLLM:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        max_output_tokens: int = 1024,
        max_tokens_field: str = "max_tokens",
        send_tool_choice: bool = True,
        timeout_seconds: float = 20.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = name
        self.model = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._api_key = api_key
        self._max_output_tokens = max_output_tokens
        self._max_tokens_field = max_tokens_field
        self._send_tool_choice = send_tool_choice
        self._timeout = timeout_seconds
        self._client = client or httpx.Client()

    def __repr__(self) -> str:  # never show the key
        return f"OpenAICompatibleLLM(name={self.name!r}, model={self.model!r}, url={self._url!r})"

    # --- request -------------------------------------------------------------------------

    @staticmethod
    def _message(message: Message) -> dict[str, Any]:
        if message.role == "tool":
            return {
                "role": "tool",
                "tool_call_id": message.tool_call_id or "",
                "content": message.content,
            }
        if message.role == "assistant" and message.tool_calls:
            payload: dict[str, Any] = {
                "role": "assistant",
                "tool_calls": [
                    {
                        **call.provider_data,  # echoed back exactly as the provider sent it
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments, ensure_ascii=False),
                        },
                    }
                    for call in message.tool_calls
                ],
            }
            if message.content:  # content is optional when tool_calls are present
                payload["content"] = message.content
            return payload
        return {"role": message.role, "content": message.content}

    def build_request(self, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
        system, rest = split_system(messages)  # one system message, first (portable)
        body: dict[str, Any] = {
            "model": self.model,
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [self._message(m) for m in rest],
            self._max_tokens_field: self._max_output_tokens,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
            if self._send_tool_choice:
                body["tool_choice"] = "auto"  # the one value every provider documents
        return body

    # --- response ------------------------------------------------------------------------

    def parse_response(self, data: dict[str, Any]) -> LLMStep:
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise LLMError(f"{self.name}: response has no choices[0].message") from None
        calls = message.get("tool_calls") or []
        if calls:
            return ToolCalls(
                tuple(
                    ToolCall(
                        id=call.get("id") or f"call_{index}",
                        name=(call.get("function") or {}).get("name", ""),
                        arguments=parse_arguments((call.get("function") or {}).get("arguments")),
                        provider_data={
                            k: v for k, v in call.items() if k not in ("id", "type", "function")
                        },
                    )
                    for index, call in enumerate(calls)
                )
            )
        return Reply(message.get("content") or "")

    def next_step(self, messages: list[Message], tools: list[ToolSpec]) -> LLMStep:
        body = self.build_request(messages, tools)
        try:
            response = self._client.post(
                self._url,
                json=body,
                timeout=self._timeout,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
            )
        except httpx.TimeoutException:
            raise LLMTimeout(f"{self.name}: the request timed out") from None
        except httpx.HTTPError as exc:
            raise LLMError(f"{self.name}: transport error ({type(exc).__name__})") from None
        if response.status_code >= 400:
            try:
                detail = error_message(response.json(), response.reason_phrase)
            except ValueError:
                detail = response.reason_phrase
            raise ProviderError(
                self.name,
                response.status_code,
                detail,
                retryable=is_retryable(response.status_code),
            )
        try:
            data = response.json()
        except ValueError:
            raise LLMError(f"{self.name}: response was not JSON") from None
        return self.parse_response(data)
