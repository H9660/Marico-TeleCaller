"""Language-model boundary (ADR-001, ADR-012, NFR-42).

The orchestrator talks to this interface only. Provider code (Gemini) sits behind it and is
not written yet: its contract note must come first (plan M0/S1, CLAUDE.md). Until then the
prototype uses FakeLLM in tests and NullLLM in the running app, which always gives the
controlled fallback.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Message:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str
    tool_call_id: str | None = None
    tool_calls: tuple["ToolCall", ...] = ()


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema of the arguments the model may send


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    # Provider fields on the call that must be sent back unchanged, never interpreted, e.g.
    # Gemini's thought signature (observed live, docs/integrations/openai-compatible.md).
    provider_data: dict[str, Any] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class ToolCalls:
    calls: tuple[ToolCall, ...]


@dataclass(frozen=True)
class Reply:
    text: str


LLMStep = ToolCalls | Reply


class LLMError(Exception):
    """The model could not produce a step (provider error, malformed output)."""

    retryable: bool = False  # a transient provider failure (429, 5xx): worth one retry (M12)


class LLMTimeout(LLMError):
    pass


class LLM(Protocol):
    def next_step(self, messages: list[Message], tools: list[ToolSpec]) -> LLMStep: ...


class NullLLM:
    """Used when no model is configured: every turn gets the controlled fallback."""

    def next_step(self, messages: list[Message], tools: list[ToolSpec]) -> LLMStep:
        raise LLMError("no language model is configured")


class FakeLLM:
    """Scripted model for tests. `script` is a list of steps, or a function of the messages.

    Every call is recorded in `calls` so tests can check what the model was shown.
    """

    def __init__(
        self,
        script: list[LLMStep] | Callable[[list[Message]], LLMStep] | None = None,
        *,
        error: Exception | None = None,
        delay: float = 0.0,
    ) -> None:
        self._script = list(script) if isinstance(script, list) else script
        self._error = error
        self._delay = delay
        self.calls: list[tuple[list[Message], list[ToolSpec]]] = []

    def next_step(self, messages: list[Message], tools: list[ToolSpec]) -> LLMStep:
        import time

        self.calls.append((list(messages), list(tools)))
        if self._delay:
            time.sleep(self._delay)
        if self._error is not None:
            raise self._error
        if callable(self._script):
            return self._script(messages)
        if not self._script:
            raise LLMError("the scripted model has no more steps")
        return self._script.pop(0)
