# Contract note: AICredits gateway (OpenAI format)

**Status:** written 2026-12-09 from AICredits' official docs. Since the prompt-caching measurement
the same day, `LLM_PROVIDER=aicredits` uses `AnthropicLLM` on `POST /v1/messages` (see
"Prompt caching and thinking"); the Chat Completions section below stays as the record of the
first integration. AICredits is a third-party gateway with a prepaid INR wallet,
in front of Claude and other models. Items marked **UNCONFIRMED** must be checked with a live
call before use.

## Why the OpenAI format, not the Messages format

AICredits serves both `POST /v1/chat/completions` and `POST /v1/messages`.
- The Messages endpoint documents only `Authorization: Bearer` for authentication. Our
  `AnthropicLLM` sends `x-api-key`.
- It documents thinking only as `{"type": "enabled", "budget_tokens": N}`, and not how to turn
  off the thinking that Claude Haiku 5.5 does by default.
- It asks for thinking blocks to be sent back unchanged, which `AnthropicLLM` does not do.

The Chat Completions endpoint uses Bearer, `tools` and `tool_choice: "auto"`, the same contract
`OpenAICompatibleLLM` already speaks with Gemini. So no new adapter is needed.

## Contract

| Item | Contract | Source |
|---|---|---|
| Endpoint | `POST https://api.aicredits.in/v1/chat/completions` (OpenAI SDK `base_url="https://api.aicredits.in/v1"`) | /docs/api-reference |
| Auth | `Authorization: Bearer sk-...`, "required for all proxy endpoints (`/v1/*`)" | /docs/api-reference, /docs/authentication |
| Model IDs | `provider/model` with a dot: `anthropic/claude-haiku-5.5`, `anthropic/claude-sonnet-5.5`. The `anthropic/` prefix is optional for Claude. | /docs/models, /docs/messages-api |
| Tools | `tools` (function definitions) and `tool_choice` (`auto`, `none`, `required`, or one function); results go back as role `tool` with `tool_call_id` | /docs/tool-calling |
| `max_tokens` | named in the docs; the adapter sends `max_tokens` | /docs/api-reference |
| Thinking on Claude through Chat Completions | **UNCONFIRMED**; not documented for this endpoint. Measured live. | n/a |
| Errors | `{"error": {"message", "type", "code"}}`. 400 invalid, 401 auth, 402 insufficient quota or key budget, 403, 413 (>10 MB), 429 RPM or concurrency, 500, 502 upstream, 503, 504 | /docs/errors |
| Retry guidance | retry 429, 500, 502 and 504 with backoff; never 400, 401 or 402; on 503 use another model | /docs/errors |
| Rate limits | per key: 60 RPM for keys made through the API, 1,000 RPM suggested in the dashboard. Concurrency per account: at least 20 after one paid top-up. Headers `X-RateLimit-Limit`, `-Remaining`, `-Reset`. | /docs/rate-limits |
| Pricing | prepaid INR wallet at the live USD/INR rate. Claude Haiku 5.5: ₹9.73 input / ₹48.65 output per 1M tokens (page verified 2026-12-06). Minimum top-up ₹50. Credits expire after 1 year. | /anthropic-compatible-api, /docs/pricing |
| Data retention | "Request and response content is kept for 7 days, then deleted." | /docs/pricing |
| Gateway headers | `X-Model-Used`, `X-Redirected-From`, `X-Model-Deprecated`. An optional `models` array falls back to other models; we do not send it, so each run measures one model. | /docs/models |

## Live checks (2026-12-09)

- `GET /v1/credits` and `GET /v1/models` answered with Bearer. The model list includes
  `anthropic/claude-haiku-5.5` and `anthropic/claude-haiku-4.5`.
- Owner keys look like `sk-live-<64 hex>`, not the `sk-<64 hex>` the docs show.
- The first live chat request returned 401 "Invalid API Key", most likely before the key was
  fully saved. Later requests with the same setup succeeded.
- `tests/live/test_live_brain.py` (tool result round trip), `anthropic/claude-haiku-5.5`:
  passed, 2.5 s for two steps.
- Scenario suite, 28 scenarios, 1 run each: 15/28 passed, with 0 invariants broken and 1
  fallback. It took 9.8 min (about 6.3 s a retailer turn, 94 turns) and cost $0.143 of credit,
  about $0.005 a scenario. The results are in the plan's M9 tier-2 entry.

## Prompt caching and thinking (measured 2026-12-09)

| Request form | Result |
|---|---|
| Chat Completions with `cache_control` on a system text part | No effect: the same input cost on every repeat; no cache fields in `usage` |
| Chat Completions with `"cache": true` (docs: /docs/prompt-caching) | Worse: `prompt_tokens` rose from 2,830 to 4,179 with no saving on repeats |
| `POST /v1/messages`, `system` text blocks with `cache_control: {"type": "ephemeral"}` on the first | **Works.** `usage.cache_creation_input_tokens` 4,248 on the first call, then `cache_read_input_tokens` 4,248; input cost ₹0.058 to ₹0.0057 |
| `/v1/messages` with `thinking: {"type": "disabled"}` | **Accepted.** 0 thinking tokens (Haiku 5.5 otherwise spent up to 300 tokens on thinking and sometimes gave no answer within `max_tokens`) |
| `/v1/messages` with `output_config.effort: "low"` only | Still 344 thinking tokens; slower and dearer than thinking off |

- Auth on `/v1/messages`: `Authorization: Bearer`, the only scheme the docs name. The
  `anthropic-version: 2026-10-21` header is accepted.
- `usage` also carries `cost` (INR) and `cost_details`; response header `X-AICredits-Cost-INR`.
- **Same 6 scenarios** (CS01, CS03, CS05, CS08, CS14, EX01), one run each:

  | Format | Cost | Time | Passed |
  |---|---|---|---|
  | Chat Completions | $0.052 | 169 s | 4/6 |
  | Messages with caching and thinking off | $0.013 (**-75%**) | 99 s (**-41%**) | 3/6 |

  Whether thinking off costs quality is open: one run each is within noise, and both runs had
  the turn-ordering bug fixed on the M11 branch. Compare over several runs after M11 merges.

## Data note

Prompts and replies pass through AICredits and are kept for 7 days. The project uses
synthetic data only, so this is acceptable for testing. A real deployment with retailer data
needs Anthropic's own API, or a reviewed data agreement with the gateway.

## Sources

- https://aicredits.in/docs
- https://aicredits.in/docs/api-reference
- https://aicredits.in/docs/authentication
- https://aicredits.in/docs/models
- https://aicredits.in/docs/messages-api
- https://aicredits.in/docs/tool-calling
- https://aicredits.in/docs/reasoning-tokens
- https://aicredits.in/docs/errors
- https://aicredits.in/docs/rate-limits
- https://aicredits.in/docs/pricing
- https://aicredits.in/anthropic-compatible-api
