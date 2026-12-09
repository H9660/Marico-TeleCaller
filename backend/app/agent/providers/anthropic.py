"""Anthropic Messages API tool use (docs/integrations/anthropic.md). Only documented fields."""

from typing import Any, Literal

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
        name: str = "anthropic",
        auth: Literal["x-api-key", "bearer"] = "x-api-key",
        thinking: Literal["default", "disabled"] = "default",
        cache_instructions: bool = False,
    ) -> None:
        """`auth="bearer"` is for gateways that document it (AICredits). `thinking="disabled"`
        sends {"type": "disabled"}; Claude Haiku 5.5 thinks by default otherwise, and its
        thinking blocks would have to be sent back with tool results, which this adapter does
        not do. `cache_instructions` marks the first system message (the fixed policy) for
        prompt caching: tools and that block form the cached prefix."""
        self.name = name
        self.model = model
        self._url = base_url.rstrip("/") + "/v1/messages"
        self._api_key = api_key
        self._version = version
        self._max_output_tokens = max_output_tokens
        self._timeout = timeout_seconds
        self._client = client or httpx.Client()
        self._auth = auth
        self._thinking = thinking
        self._cache_instructions = cache_instructions

    def __repr__(self) -> str:  # never show the key
        return f"AnthropicLLM(model={self.model!r}, url={self._url!r})"

    def _system(self, messages: list[Message]) -> str | list[dict[str, Any]]:
        if not self._cache_instructions:
            return split_system(messages)[0]
        # One text block per system message, the fixed policy first and marked: the per-turn
        # state after it changes every turn and must stay outside the cached prefix.
        blocks: list[dict[str, Any]] = [
            {"type": "text", "text": m.content}
            for m in messages
            if m.role == "system" and m.content
        ]
        if blocks:
            blocks[0]["cache_control"] = {"type": "ephemeral"}
        return blocks

    def build_request(self, messages: list[Message], tools: list[ToolSpec]) -> dict[str, Any]:
        system = self._system(messages)  # system is top-level, never a message role
        _, rest = split_system(messages)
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
        if self._thinking == "disabled":
            body["thinking"] = {"type": "disabled"}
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
                    **(
                        {"Authorization": f"Bearer {self._api_key}"}
                        if self._auth == "bearer"
                        else {"x-api-key": self._api_key}
                    ),
                    "anthropic-version": self._version,
                    "content-type": "application/json",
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
            return self.parse_response(response.json())
        except ValueError:
            raise LLMError(f"{self.name}: response was not JSON") from None
