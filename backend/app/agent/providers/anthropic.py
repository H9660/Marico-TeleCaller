"""Anthropic Messages API tool use (docs/integrations/anthropic.md). Only documented fields."""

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

DEFAULT_BASE_URL = "https://api.anthropic.com"


class AnthropicLLM:
    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        version: str,
        base_url: str = DEFAULT_BASE_URL,
        max_output_tokens: int = 1024,
        timeout_seconds: float = 20.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = "anthropic"
        self.model = model
        self._url = base_url.rstrip("/") + "/v1/messages"
        self._api_key = api_key
        self._version = version
        self._max_output_tokens = max_output_tokens
        self._timeout = timeout_seconds
        self._client = client or httpx.Client()

    def __repr__(self) -> str:  # never show the key
        return f"AnthropicLLM(model={self.model!r}, url={self._url!r})"

    def build_request(self, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
        system, rest = split_system(messages)  # system is top-level, never a message role
        converted: list[dict[str, Any]] = []
        for message in rest:
            if message.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": message.tool_call_id or "",
                    "content": message.content,
                }
                # All results for one model step go in one user message.
                if (
                    converted
                    and converted[-1]["role"] == "user"
                    and isinstance(converted[-1]["content"], list)
                    and converted[-1].get("_tool_results")
                ):
                    converted[-1]["content"].append(block)
                else:
                    converted.append({"role": "user", "content": [block], "_tool_results": True})
            elif message.role == "assistant" and message.tool_calls:
                blocks: list[dict[str, Any]] = []
                if message.content:
                    blocks.append({"type": "text", "text": message.content})
                blocks += [
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                    for c in message.tool_calls
                ]
                converted.append({"role": "assistant", "content": blocks})
            else:
                converted.append({"role": message.role, "content": message.content})
        for item in converted:
            item.pop("_tool_results", None)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self._max_output_tokens,
            "messages": converted,
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
        return body

    def parse_response(self, data: dict[str, Any]) -> LLMStep:
        blocks = data.get("content")
        if not isinstance(blocks, list):
            raise LLMError("anthropic: response has no content blocks")
        calls = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
        if calls:
            return ToolCalls(
                tuple(
                    ToolCall(
                        id=b.get("id") or f"call_{i}",
                        name=b.get("name", ""),
                        arguments=parse_arguments(b.get("input")),
                    )
                    for i, b in enumerate(calls)
                )
            )
        text = "".join(
            b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        return Reply(text)

    def next_step(self, messages: list[Message], tools: list[ToolSpec]) -> LLMStep:
        body = self.build_request(messages, tools)
        try:
            response = self._client.post(
                self._url,
                json=body,
                timeout=self._timeout,
                headers={
                    "x-api-key": self._api_key,
                    "anthropic-version": self._version,
                    "content-type": "application/json",
                },
            )
        except httpx.TimeoutException:
            raise LLMTimeout("anthropic: the request timed out") from None
        except httpx.HTTPError as exc:
            raise LLMError(f"anthropic: transport error ({type(exc).__name__})") from None
        if response.status_code >= 400:
            try:
                detail = error_message(response.json(), response.reason_phrase)
            except ValueError:
                detail = response.reason_phrase
            raise ProviderError(
                "anthropic",
                response.status_code,
                detail,
                retryable=is_retryable(response.status_code),
            )
        try:
            return self.parse_response(response.json())
        except ValueError:
            raise LLMError("anthropic: response was not JSON") from None
