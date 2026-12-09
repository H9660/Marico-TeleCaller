"""Claude Code headless mode as the agent's brain (docs/integrations/claude-code.md).

Developer testing only (ADR-019 amendment): it runs the local `claude -p` CLI on the host.
Claude Code's own tools are turned off, so it only chooses the next step; the backend still
runs every tool (ADR-001). Each step is one CLI run that returns a structured JSON answer.

What reaches the CLI: the conversation goes in on stdin and the system prompt in a temporary
file. The command line carries only our own constants (flags, the model, tool names), so no
retailer text passes through the Windows command shell.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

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
from app.agent.providers.common import parse_arguments, split_system

OUTPUT_RULES = """\
# How to answer
You decide the agent's next step. You have no tools of your own: answer only with the \
structured output.
- To use one or more of the tools below, set kind to "tool_calls" and list the calls, each \
with the tool's name and its arguments as a JSON object that matches the tool's parameters.
- To speak to the retailer, set kind to "reply" and put the exact words to say in text.
The conversation so far, including the results of earlier tool calls, is in the user message.
"""


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: str


Runner = Callable[[list[str], str, str, float], RunResult]


def _kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform == "win32":  # the .cmd shim starts node as a child: kill the whole tree
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    else:
        proc.kill()


def run_cli(args: list[str], stdin: str, cwd: str, timeout: float) -> RunResult:
    proc = subprocess.Popen(
        args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,  # may echo prompt text: never kept or logged
        text=True,
        encoding="utf-8",
        cwd=cwd,
    )
    try:
        stdout, _ = proc.communicate(stdin, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        proc.communicate()
        raise LLMTimeout("claude_code: the CLI run timed out") from None
    return RunResult(proc.returncode, stdout)


def resolve_command(command: str) -> str:
    """The CLI's path. On Windows npm installs a `.cmd` shim next to an extensionless one."""
    if sys.platform == "win32":
        found = shutil.which(command + ".cmd") or shutil.which(command)
    else:
        found = shutil.which(command)
    if not found:
        raise LLMError(f"claude_code: command {command!r} not found on PATH")
    return found


def output_schema(tools: list[ToolSpec]) -> dict[str, Any]:
    call: dict[str, Any] = {
        "type": "object",
        "properties": {"name": {"type": "string"}, "arguments": {"type": "object"}},
        "required": ["name", "arguments"],
    }
    if tools:
        call["properties"]["name"]["enum"] = [t.name for t in tools]
    return {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["reply", "tool_calls"]},
            "text": {"type": "string"},
            "calls": {"type": "array", "items": call},
        },
        "required": ["kind"],
    }


def render_system(messages: list[Message], tools: list[ToolSpec]) -> str:
    system, _ = split_system(messages)
    parts = [system] if system else []
    parts.append(OUTPUT_RULES)
    if tools:
        lines = ["# Tools"]
        for t in tools:
            lines.append(f"## {t.name}\n{t.description}\nParameters (JSON Schema):")
            lines.append(json.dumps(t.parameters, ensure_ascii=False, sort_keys=True))
        parts.append("\n".join(lines))
    else:
        parts.append("# Tools\nNone available: reply to the retailer.")
    return "\n\n".join(parts)


def render_conversation(messages: list[Message]) -> str:
    _, rest = split_system(messages)
    lines = ["<conversation>"]
    for m in rest:
        if m.role == "assistant" and m.tool_calls:
            if m.content:
                lines.append(f"[assistant] {m.content}")
            for c in m.tool_calls:
                args = json.dumps(c.arguments, ensure_ascii=False, sort_keys=True)
                lines.append(f"[assistant called tool id={c.id}] {c.name} {args}")
        elif m.role == "tool":
            lines.append(f"[tool result id={m.tool_call_id or '?'}] {m.content}")
        else:
            lines.append(f"[{m.role}] {m.content}")
    lines.append("</conversation>")
    lines.append("Decide the agent's next step.")
    return "\n".join(lines)


class ClaudeCodeLLM:
    def __init__(
        self,
        *,
        model: str,
        effort: str = "low",
        command: str = "claude",
        timeout_seconds: float = 60.0,
        runner: Runner | None = None,
    ) -> None:
        self.name = "claude_code"
        self.model = model
        self._effort = effort
        self._command = command
        self._timeout = timeout_seconds
        self._runner = runner or run_cli

    def __repr__(self) -> str:
        return f"ClaudeCodeLLM(model={self.model!r}, effort={self._effort!r})"

    def build_args(self, executable: str, system_file: str, tools: list[ToolSpec]) -> list[str]:
        return [
            executable,
            "-p",
            "--model",
            self.model,
            "--effort",
            self._effort,
            "--tools",
            "",  # no built-in tools: the backend runs every tool (ADR-001)
            "--system-prompt-file",
            system_file,
            "--json-schema",
            json.dumps(output_schema(tools), separators=(",", ":")),
            "--output-format",
            "json",
            "--no-session-persistence",
            "--setting-sources",
            "",  # ignore user, project and local settings
            "--strict-mcp-config",  # and every MCP server
        ]

    def parse_output(self, stdout: str) -> LLMStep:
        try:
            data = json.loads(stdout)
        except ValueError:
            raise LLMError("claude_code: output was not JSON") from None
        if not isinstance(data, dict):
            raise LLMError("claude_code: output was not a JSON object")
        if data.get("is_error") or data.get("subtype") != "success":
            raise LLMError(f"claude_code: run failed ({data.get('subtype')!s:.40})")
        answer = data.get("structured_output")
        if not isinstance(answer, dict):
            raise LLMError("claude_code: no structured output")
        calls = answer.get("calls") if answer.get("kind") == "tool_calls" else None
        if isinstance(calls, list) and calls:
            # Claude Code gives calls no ids: ours pair each call with its result.
            calls = [c if isinstance(c, dict) else {} for c in calls]
            return ToolCalls(
                tuple(
                    ToolCall(
                        id=f"call_{uuid4().hex[:12]}",
                        name=str(c.get("name", "")),
                        arguments=parse_arguments(c.get("arguments")),
                    )
                    for c in calls
                )
            )
        text = answer.get("text")
        if not isinstance(text, str) or not text.strip():
            raise LLMError("claude_code: empty reply")
        return Reply(text)

    def next_step(self, messages: list[Message], tools: list[ToolSpec]) -> LLMStep:
        executable = resolve_command(self._command)
        with tempfile.TemporaryDirectory(prefix="marico_cc_") as work:
            system_file = os.path.join(work, "system.txt")
            with open(system_file, "w", encoding="utf-8") as f:
                f.write(render_system(messages, tools))
            args = self.build_args(executable, system_file, tools)
            # An empty working folder, so no project instructions are picked up.
            result = self._runner(args, render_conversation(messages), work, self._timeout)
        if result.returncode != 0:
            raise LLMError(f"claude_code: the CLI exited with code {result.returncode}")
        return self.parse_output(result.stdout)
