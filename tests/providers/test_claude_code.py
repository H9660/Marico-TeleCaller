"""Claude Code headless brain (docs/integrations/claude-code.md), with a fake CLI runner.

The fake returns the result object shape recorded from a live run of Claude Code 2.1.257.
"""

import json
from pathlib import Path

import pytest

from app.agent.llm import LLMError, LLMTimeout, Message, Reply, ToolCall, ToolCalls
from app.agent.providers import claude_code
from app.agent.providers.claude_code import ClaudeCodeLLM, RunResult, output_schema
from app.agent.providers.factory import build_llm
from app.agent.tools import tool_specs
from app.core.config import Settings

REAL_RESOLVE_COMMAND = claude_code.resolve_command  # the autouse fixture replaces it
RETAILER_TEXT = "Namaste, mujhe Parachute 2 carton chahiye & kuch aur"


def _result(structured, *, subtype="success", is_error=False) -> str:
    return json.dumps(
        {
            "type": "result",
            "subtype": subtype,
            "is_error": is_error,
            "structured_output": structured,
            "result": json.dumps(structured),
        }
    )


class FakeRunner:
    def __init__(self, *outputs: RunResult | Exception) -> None:
        self.outputs = list(outputs)
        self.seen: list[dict] = []

    def __call__(self, args, stdin, cwd, timeout):
        system_file = args[args.index("--system-prompt-file") + 1]
        self.seen.append(
            {
                "args": list(args),
                "stdin": stdin,
                "cwd": cwd,
                "timeout": timeout,
                "system": Path(system_file).read_text(encoding="utf-8"),
                "cwd_files": sorted(p.name for p in Path(cwd).iterdir()),
            }
        )
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


@pytest.fixture(autouse=True)
def _cli_on_path(monkeypatch):
    monkeypatch.setattr(claude_code, "resolve_command", lambda command: "/bin/claude")


def _tools():
    return [s for s in tool_specs() if s.name in ("find_products", "update_order_draft")]


def _llm(runner) -> ClaudeCodeLLM:
    return ClaudeCodeLLM(model="claude-haiku-5-5", runner=runner, timeout_seconds=30)


def test_a_tool_call_comes_back_as_tool_calls_with_fresh_ids():
    runner = FakeRunner(
        RunResult(
            0,
            _result(
                {
                    "kind": "tool_calls",
                    "calls": [
                        {"name": "find_products", "arguments": {"text": "Parachute"}},
                        {"name": "find_products", "arguments": {"text": "Saffola"}},
                    ],
                }
            ),
        )
    )
    step = _llm(runner).next_step([Message("user", RETAILER_TEXT)], _tools())
    assert isinstance(step, ToolCalls)
    assert [c.name for c in step.calls] == ["find_products", "find_products"]
    assert step.calls[0].arguments == {"text": "Parachute"}
    assert len({c.id for c in step.calls}) == 2


def test_a_reply_comes_back_as_reply():
    runner = FakeRunner(RunResult(0, _result({"kind": "reply", "text": "Ji, bataiye."})))
    assert _llm(runner).next_step([Message("user", "Hello")], _tools()) == Reply("Ji, bataiye.")


def test_built_in_tools_settings_and_mcp_are_off_and_text_stays_off_the_command_line():
    runner = FakeRunner(RunResult(0, _result({"kind": "reply", "text": "Ok"})))
    _llm(runner).next_step(
        [Message("system", "Be polite."), Message("user", RETAILER_TEXT)], _tools()
    )
    seen = runner.seen[0]
    args = seen["args"]
    assert args[args.index("--tools") + 1] == ""
    assert args[args.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in args and "--no-session-persistence" in args
    assert args[args.index("--model") + 1] == "claude-haiku-5-5"
    assert args[args.index("--effort") + 1] == "low"
    assert args[args.index("--output-format") + 1] == "json"
    # Retailer and system text never pass through the (Windows) command shell.
    joined = " ".join(args)
    assert "Namaste" not in joined and "Be polite" not in joined
    assert RETAILER_TEXT in seen["stdin"]
    assert "Be polite." in seen["system"] and "## find_products" in seen["system"]
    # The CLI runs in an empty folder: only our system prompt file is there.
    assert seen["cwd_files"] == ["system.txt"]
    assert seen["timeout"] == 30


def test_the_schema_limits_tool_names_to_the_offered_tools():
    schema = output_schema(_tools())
    names = schema["properties"]["calls"]["items"]["properties"]["name"]["enum"]
    assert sorted(names) == ["find_products", "update_order_draft"]
    assert "enum" not in output_schema([])["properties"]["calls"]["items"]["properties"]["name"]


def test_the_tool_result_round_trip_is_rendered_with_matching_ids():
    runner = FakeRunner(RunResult(0, _result({"kind": "reply", "text": "Haan, hai."})))
    call = ToolCall(id="call_abc", name="find_products", arguments={"text": "Parachute"})
    messages = [
        Message("user", "Parachute hai?"),
        Message("assistant", "", tool_calls=(call,)),
        Message("tool", '{"ok": true}', tool_call_id="call_abc"),
    ]
    assert _llm(runner).next_step(messages, _tools()) == Reply("Haan, hai.")
    stdin = runner.seen[0]["stdin"]
    assert '[assistant called tool id=call_abc] find_products {"text": "Parachute"}' in stdin
    assert '[tool result id=call_abc] {"ok": true}' in stdin
    assert stdin.index("called tool") < stdin.index("tool result")


def test_malformed_arguments_become_a_key_the_strict_schema_rejects():
    bad_call = {"name": "update_order_draft", "arguments": "x"}
    runner = FakeRunner(RunResult(0, _result({"kind": "tool_calls", "calls": [bad_call]})))
    step = _llm(runner).next_step([Message("user", "hi")], _tools())
    assert isinstance(step, ToolCalls) and step.calls[0].arguments != {}


@pytest.mark.parametrize(
    "result",
    [
        RunResult(1, ""),  # the CLI failed
        RunResult(0, "not json"),
        RunResult(0, "[]"),
        RunResult(0, _result({"kind": "reply", "text": "x"}, subtype="error_max_turns")),
        RunResult(0, _result({"kind": "reply", "text": "x"}, is_error=True)),
        RunResult(0, _result(None)),  # no structured output
        RunResult(0, _result({"kind": "reply", "text": "  "})),  # empty reply
        RunResult(0, _result({"kind": "tool_calls", "calls": []})),  # no calls, no text
    ],
)
def test_failures_raise_llm_error_without_echoing_output(result):
    with pytest.raises(LLMError) as err:
        _llm(FakeRunner(result)).next_step([Message("user", RETAILER_TEXT)], _tools())
    assert "Namaste" not in str(err.value)


def test_a_timeout_is_an_llm_timeout():
    runner = FakeRunner(LLMTimeout("claude_code: the CLI run timed out"))
    with pytest.raises(LLMTimeout):
        _llm(runner).next_step([Message("user", "hi")], _tools())


def test_a_missing_cli_fails_clearly(monkeypatch):
    monkeypatch.setattr(claude_code.shutil, "which", lambda name: None)
    with pytest.raises(LLMError, match="not found"):
        REAL_RESOLVE_COMMAND("claude")


def test_the_factory_selects_claude_code_without_any_key():
    llm = build_llm(
        Settings(
            _env_file=None,
            brain="llm",
            llm_provider="claude_code",
            llm_model="claude-haiku-5-5",
            claude_code_effort="medium",
        )
    )
    assert isinstance(llm, ClaudeCodeLLM) and llm.model == "claude-haiku-5-5"
    assert "medium" in repr(llm)
