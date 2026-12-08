# Contract note: OpenAI-compatible Chat Completions (tool calling)

**Status:** written 2026-12-08 from official documentation (spike S1). Used by the
`OpenAICompatibleLLM` adapter for OpenAI, Gemini (compatibility layer), vLLM, Ollama and
llama.cpp. Items marked **UNCONFIRMED** were not stated in the pages read. They are handled
defensively in code and verified by the live smoke test (`tests/live/`).

## Request

| Item | Contract | Source |
|---|---|---|
| Endpoint | `POST {base_url}/chat/completions` | OpenAI reference: developers.openai.com/api/reference/resources/chat |
| Auth | `Authorization: Bearer <key>` | OpenAI openapi.yaml curl examples; Gemini docs/openai |
| `model` | string, required | OpenAI reference |
| `messages` | roles `system`, `user`, `assistant`, `tool` | OpenAI reference |
| assistant tool-call message | `content` optional when `tool_calls` present; `tool_calls[] = {id, type:"function", function:{name, arguments}}` | OpenAI reference |
| tool result message | `{role:"tool", tool_call_id, content}` | OpenAI reference (`ChatCompletionToolMessageParam`) |
| `tools` | nested: `[{type:"function", function:{name, description, parameters, strict}}]`; name `[a-zA-Z0-9_-]{1,64}` | OpenAI reference (verbatim) |
| `tool_choice` | `none` / `auto` / `required` / named; `auto` is default when tools are present | OpenAI reference |
| `max_completion_tokens` | OpenAI's current field; `max_tokens` is deprecated there | OpenAI reference |
| `temperature` | 0-2 | OpenAI reference |

## Response

| Item | Contract | Source |
|---|---|---|
| `choices[0].message.content` | string or null (null alongside tool calls) | OpenAI reference |
| `choices[0].message.tool_calls[]` | `{id, type:"function", function:{name, arguments}}`; `arguments` is a **JSON string** and "the model does not always generate valid JSON" | OpenAI reference (verbatim) |
| `finish_reason` | `stop`, `length`, `tool_calls`, `content_filter`, `function_call` (deprecated) | OpenAI reference (verbatim) |

**Handling malformed arguments:** the adapter never trusts `arguments`. Invalid JSON becomes
a call whose arguments fail the tool's strict schema, so the backend answers
`INVALID_ARGUMENTS` and the model can correct itself. The model is never trusted to be right.

## Errors

| Status | Meaning | Source |
|---|---|---|
| 401 | invalid authentication / incorrect key | OpenAI error-codes guide |
| 429 | rate limit, quota or spend limits; honour `Retry-After` | OpenAI error-codes guide; Gemini troubleshooting (`429 RESOURCE_EXHAUSTED`) |
| 500 / 503 | server error / overloaded | OpenAI error-codes guide; Gemini troubleshooting (`503 UNAVAILABLE`) |
| 400 / 403 | client error, bad key or permission; do not retry | Gemini troubleshooting |

**UNCONFIRMED:** the error body shape. The adapter reads `error.message` if present and
otherwise uses the status code alone.

## Provider specifics

### OpenAI
- Base URL `https://api.openai.com/v1`. Uses `max_completion_tokens`.
- OpenAI recommends its Responses API for new projects, and says some newer models need it
  for tool calling. Chat Completions remains documented and supported. Choose a model that
  supports tools on Chat Completions.

### Gemini (OpenAI compatibility layer)
- Base URL `https://generativelanguage.googleapis.com/v1beta/openai/`, key as Bearer
  (`GEMINI_API_KEY`). Source: Gemini docs/openai (read in full).
- `tools` and `tool_choice: "auto"` are shown in Google's example. The layer is
  **beta** ("Support for the OpenAI libraries is still in beta").
- **UNCONFIRMED on this layer:** that `role:"tool"` messages with `tool_call_id` are accepted,
  the `tool_calls` response shape, `tool_choice` values other than `auto`, and support for
  `$ref`/`$defs`/`anyOf` in schemas. The adapter therefore sends only `tool_choice:"auto"`
  and sends simplified schemas (below). The live smoke test confirms the tool-result round
  trip.
- Models listed on Google's models page include `gemini-3.8-flash`, `gemini-3.6-flash`,
  `gemini-3.5-flash-lite` and `gemini-4-hydrogen`. The page does not say which support
  function calling, so the model is a setting and is chosen by the live test.
- Note from Google's docs: temperature is ignored on Gemini 3.6+ and 4 models.

#### Observed live (2026-12-08, `pytest -m live tests/live`, one key, from India)
These are observations, not documented guarantees. Re-check them when the model changes.
- **Confirmed:** the `tool_calls` response shape, and that `role:"tool"` messages with
  `tool_call_id` are accepted. The round trip passes on `gemini-3.5-flash-lite` and
  `gemini-3.1-flash-lite`.
- **Thought signatures are required.** Each tool call in the response carries an extra field,
  `extra_content: {"google": {"thought_signature": "<opaque string>"}}`. If the next request
  does not send it back on the assistant's `tool_calls`, Gemini answers HTTP 400
  ("Function call is missing a thought_signature in functionCall parts"). The adapter keeps
  every tool-call field other than `id`/`type`/`function` in `ToolCall.provider_data` and
  echoes it back unchanged. It never reads the field.
- `gemini-2.5-flash` returns 404 ("no longer available to new users").
- Latency of one short request (seconds, `reasoning_effort` default / `low`):
  `gemini-3.5-flash-lite` 2.2 / 1.4; `gemini-3.1-flash-lite` 2.0, but the round trip
  varied from 2.7s to over 20s; `gemini-3.6-flash` 6.0 / timeout; `gemini-3.8-flash`
  timeout / 23.5; `gemini-3.5-flash` timeout / 503 "high demand". Only the flash-lite
  models fit a voice turn budget, so the recommended setting is
  `LLM_MODEL=gemini-3.5-flash-lite`. `reasoning_effort` is not sent by the adapter.

### vLLM (self-hosted small models)
- Start with tool calling enabled (mandatory flag): `vllm serve <model>
  --enable-auto-tool-choice --tool-call-parser <parser> [--chat-template <file>]`.
- Parsers by family: `hermes` (Hermes 2/3, Qwen2.5), `llama3_json` (Llama 3.1/3.2),
  `mistral` (Mistral 7B Instruct v0.3), and others. vLLM warns that Llama's smaller models
  "frequently fail" to emit tool calls.
- `--api-key` "will require one of these keys to be presented in the header", but it covers
  only `/v1` and some other prefixes: "Do not rely on --api-key alone to secure vLLM."
  **UNCONFIRMED:** the header format (assumed Bearer, as the OpenAI client sends it).
- `tool_choice`: `auto`, `required`, `none` and named are supported (with a parser loaded).
  Without strict mode, arguments "may occasionally be malformed".
- **UNCONFIRMED:** a verbatim example of returning a `role:"tool"` message. The chat template
  is stated to handle tool-role messages.

### Ollama
- `/v1/chat/completions` supports `tools`; **`tool_choice` is not supported**, so the adapter
  can omit it (`send_tool_choice=False`). The local server ignores the API key; the client
  must send some value.

### llama.cpp server
- Tool calling with `llama-server --jinja`. Native formats include Llama 3.x, Qwen 2.5,
  Hermes 2/3 and Mistral Nemo, with a generic fallback. `--api-key KEY` sets authentication.
  Extreme KV-cache quantisation "can substantially degrade the model's tool calling
  performance".

## Streaming (M11, not used yet: live check pending)

ADR-017 asks for streaming LLM output, so the voice path can speak the first sentence while
the rest is still being generated. Read 2026-12-08:
- **Documented** ([CC], [SE] below):
  - `stream: true` streams "server-sent events".
  - The stream ends with `data: [DONE]`.
  - `stream_options.include_usage` adds a final chunk with usage and empty `choices`.
  - Each chunk is a `chat.completion.chunk` with `choices[].delta` (`role`, `content`,
    `tool_calls`) and `finish_reason` (`stop`, `length`, `tool_calls`, `content_filter`).
  - `delta.tool_calls[]` items carry `index`, an optional `id`, an optional `type` and an
    optional `function` with `name` and `arguments`.
- **Gemini** ([GO]) "supports streaming responses". Its example has no tools.
- **UNCONFIRMED:**
  - **arguments:** whether a tool call's `arguments` arrive in fragments to concatenate by
    `index`, or whole;
  - **Gemini, tools:** whether Gemini streams tool calls at all;
  - **Gemini, thought signature:** where it is placed in a streamed tool call. Non-streamed
    responses carry it on the tool call (`extra_content.google.thought_signature`, observed
    live in S1), and it must be echoed back;
  - **errors and cancel:** the shape of an error inside a stream, and whether closing the
    connection stops generation.
- **Consequence for M11:** streaming is not implemented until a live check against Gemini
  answers these questions (blocked on the owner's Gemini top-up). Until then the voice path
  calls the model without streaming, and speaks the guarded reply sentence by sentence.

Sources for this section: [CC] https://developers.openai.com/api/reference/resources/chat,
[SE] https://developers.openai.com/api/reference/resources/chat/subresources/completions/streaming-events,
[GO] https://aistudio.google.com/docs/openai.

## Schema portability (applies to every provider)

The tool argument schemas are generated by pydantic. Before they are sent, the adapter
layer **simplifies** them: `$ref`/`$defs` are inlined, optional `anyOf [X, null]` becomes
`X`, and `title` is dropped. This uses only features every provider above documents
(type, properties, required, enum, description, min/max). The backend still validates
against the full strict model, so nothing is lost.

## Sources
- https://developers.openai.com/api/reference/resources/chat
- https://developers.openai.com/api/docs/guides/function-calling
- https://developers.openai.com/api/docs/guides/error-codes
- https://aistudio.google.com/docs/openai (from ai.google.dev/gemini-api/docs/openai)
- https://aistudio.google.com/docs/models, https://aistudio.google.com/docs/troubleshooting
- https://docs.vllm.ai/en/latest/features/tool_calling.html, https://docs.vllm.ai/en/latest/cli/serve.html
- https://docs.ollama.com/api/openai-compatibility
- https://github.com/ggml-org/llama.cpp/blob/master/docs/function-calling.md
