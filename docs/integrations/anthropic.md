# Contract note: Anthropic Messages API (tool use)

**Status:** written 2026-12-08 from official documentation (spike S1). Used by the
`AnthropicLLM` adapter. Not configured by default; the owner uses Gemini for now. Items
marked **UNCONFIRMED** are handled defensively and must be checked with a live call before
use.

| Item | Contract | Source |
|---|---|---|
| Endpoint | `POST https://api.anthropic.com/v1/messages` | platform.claude.com/docs/en/api/messages |
| Headers | `x-api-key`, `content-type: application/json`, `anthropic-version` | curl examples in tool-use overview |
| `anthropic-version` | examples use `2026-10-21`; the reference lists it as optional. **UNCONFIRMED** default. The adapter sends it, configurable. | same |
| `model` | string (e.g. `claude-haiku-5-5`, "Fastest model for high-volume, real-time tasks") | messages reference |
| `max_tokens` | present in every example; the adapter always sends it | messages reference |
| `system` | top-level parameter (string or text blocks); not a message role | messages reference |
| `messages` | alternating `user` / `assistant`; "Consecutive user or assistant turns ... will be combined" | messages reference |
| `tools` | `[{name, description, input_schema}]`; name `^[a-zA-Z0-9_-]{1,128}$` | define-tools page |
| `tool_choice` | `auto` (default), `any`, `tool`, `none`; `any`/`tool` return 400 on some newer models | define-tools page |
| response `content` | blocks: `{type:"text", text}` and `{type:"tool_use", id, name, input}` | define-tools example |
| `stop_reason` | `"tool_use"` when tools are called. Other values (**UNCONFIRMED**, summary only): `end_turn`, `max_tokens`, `stop_sequence`, `pause_turn`, `refusal` | tool-use overview |
| tool results | next user message with `[{type:"tool_result", tool_use_id, content, is_error?}]`; the assistant's content is sent back unchanged first | tool-use overview, messages reference |
| errors | `{"type":"error","error":{"type","message"},"request_id"}`; 400, 401, 403, 404, 413, 429, 500, 504, 529 overloaded | errors page |
| retry guidance | retry 408, 409, 429, 500+; honour `retry-after` | errors page |
| `temperature` | **UNCONFIRMED** (not in pages read); the adapter does not send it | n/a |

**Adapter rules:** system messages are joined into the top-level `system`; all tool results
for one model step go in one user message; mid-conversation system messages are never sent
(the orchestrator carries policy updates inside tool results instead).

## Sources
- https://platform.claude.com/docs/en/api/messages
- https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview
- https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools
- https://platform.claude.com/docs/en/api/errors
