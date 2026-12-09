# Contract note: Claude Code headless mode as a test brain

**Status:** written 2026-12-09 from the official headless and legal pages, `claude --help`
(Claude Code 2.1.257) and a live run. Used by the `ClaudeCodeLLM` adapter
(`LLM_PROVIDER=claude_code`). **Developer testing only** (ADR-019 amendment): not for the
demo, production, or any use on behalf of other people.

## Why "testing only"

Anthropic's legal and compliance page says subscription (OAuth) login "is designed to support
ordinary use of Claude Code", and that developers building products or services "should use
API key authentication through Claude Console or a supported cloud provider". The adapter
therefore only lets the owner exercise the agent on their own machine with their own login.
A deployed agent uses the Anthropic API adapter (`docs/integrations/anthropic.md`) instead.

## Invocation

| Item | Contract | Source |
|---|---|---|
| Print mode | `claude -p`; the prompt is read from stdin when not given as an argument | headless page; live run |
| Model | `--model <alias or full name>`; the alias `haiku` resolved to Haiku 4.5 on 2.1.257, so pass the full name (e.g. `claude-haiku-5-5`) | `--help`; live run |
| Effort | `--effort low\|medium\|high\|xhigh\|max` | `--help` |
| No built-in tools | `--tools ""` ("Use \"\" to disable all tools") | `--help` |
| System prompt | `--system-prompt-file <path>` replaces the default system prompt | headless page; `--help` |
| Structured answer | `--json-schema '<schema>'` with `--output-format json`; the answer is in `structured_output`, which may be absent if the run ends without valid output | headless page |
| Isolation | `--setting-sources ""` (no user, project or local settings), `--strict-mcp-config` (no MCP servers), `--no-session-persistence` | `--help` |
| Not used | `--bare`: it "never reads OAuth credentials", so it needs an API key | headless page |

## Result object (`--output-format json`)

Observed on 2.1.257 (field names beyond `structured_output` are **observed, not documented**
on the pages read): `type: "result"`, `subtype: "success"` on success, `is_error`,
`structured_output`, `result` (the same answer as text), `duration_ms`, `duration_api_ms`,
`num_turns`, `total_cost_usd`, `usage`, `modelUsage`.

## Adapter rules

- The backend runs every tool (ADR-001). Claude Code gets no tools; it answers
  `{kind: "reply", text}` or `{kind: "tool_calls", calls: [{name, arguments}]}`. Tool names are
  limited by an `enum` of the tools offered; arguments are validated by the backend's strict
  models as with every provider.
- Claude Code gives calls no ids; the adapter makes them, and renders earlier calls and their
  results into the conversation it sends on stdin.
- Only constants reach the command line (flags, model, tool names). Conversation text goes on
  stdin and the system prompt in a temporary file, so no retailer text passes through the
  Windows command shell. stderr is discarded, never logged.
- The CLI runs in an empty temporary folder, so no project `CLAUDE.md` is loaded.
- Any failure (non-zero exit, `is_error`, a non-success `subtype`, no structured output, an
  empty reply) is an `LLMError`, so the turn gets the controlled fallback. A timeout kills the
  process tree and raises `LLMTimeout`.

## Live measurements (2026-12-09, owner's machine)

- One step on `claude-haiku-5-5`, effort `low`, small prompt: about 4 s end to end, of which
  about 2.5 s is model time. On the default effort, Haiku 4.5 took 12.8 s and 4 internal turns.
- Each run adds about 900 input tokens of Claude Code's own and one small side request.
- `tests/live/test_live_brain.py` (tool result round trip): passed, 15.6 s for two steps.
- Scenario suite, 28 scenarios, 1 run each: 19/28 passed, with no fallbacks, provider errors or
  broken invariants. It took 20.7 min, about 44 s a scenario or about 20 s a retailer turn.
  Details are in the plan's M9 tier-2 entry.
- Too slow for voice (two steps per turn is 8 s or more); fine for text testing.

## Sources

- https://code.claude.com/docs/en/headless
- https://code.claude.com/docs/en/legal-and-compliance
- https://code.claude.com/docs/en/agent-sdk/overview
- `claude --help`, Claude Code 2.1.257
