"""Pieces shared by every provider adapter (ADR-019)."""

import json
from typing import Any

from app.agent.llm import LLMError, Message

MALFORMED_ARGUMENTS_KEY = "__malformed_arguments__"


class ProviderError(LLMError):
    """The provider refused or failed. Never carries the API key or the request body."""

    def __init__(self, provider: str, status: int, message: str, *, retryable: bool) -> None:
        super().__init__(f"{provider} returned HTTP {status}: {message}")
        self.provider = provider
        self.status = status
        self.retryable = retryable


def is_retryable(status: int) -> bool:
    """Retry only transient failures: 408, 409, 429 and 5xx (529 is Anthropic's overloaded)."""
    return status in (408, 409, 429) or status >= 500


def parse_arguments(raw: Any) -> dict[str, Any]:
    """Tool arguments as a dict. Never trust them: a model "does not always generate valid
    JSON" (OpenAI docs). Anything unusable becomes a key the strict tool schema rejects, so the
    backend answers INVALID_ARGUMENTS and the model can correct itself."""
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return {MALFORMED_ARGUMENTS_KEY: True}
        return value if isinstance(value, dict) else {MALFORMED_ARGUMENTS_KEY: True}
    return {MALFORMED_ARGUMENTS_KEY: True}


def split_system(messages: list[Message]) -> tuple[str, list[Message]]:
    """All system messages joined into one instruction, plus the rest in order."""
    system = "\n\n".join(m.content for m in messages if m.role == "system" and m.content)
    return system, [m for m in messages if m.role != "system"]


def error_message(body: Any, fallback: str) -> str:
    """Best-effort error text: `error.message` when present (shape not confirmed everywhere)."""
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"][:300]
    if isinstance(body, list) and body and isinstance(body[0], dict):
        return error_message(body[0], fallback)
    return fallback


def portable_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Simplify a pydantic JSON schema to features every provider documents (ADR-019):
    inline $ref/$defs, turn optional `anyOf [X, null]` into X, and drop titles and defaults.
    The backend still validates against the full strict model."""
    definitions = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            target = definitions[node["$ref"].rsplit("/", 1)[-1]]
            merged = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
            return walk(merged)
        if "anyOf" in node:
            options = [
                o for o in node["anyOf"] if not (isinstance(o, dict) and o.get("type") == "null")
            ]
            if len(options) == 1:
                rest = {k: v for k, v in node.items() if k != "anyOf"}
                return walk({**options[0], **rest})
        return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title", "default")}

    return walk(schema)
