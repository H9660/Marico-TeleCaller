# Runbook: a small model on a Kaggle GPU, reached through a Cloudflare quick tunnel

**Purpose:** prototype testing of the `BRAIN=slm` pipeline only (ADR-019). Not for the live
demo or production. Kaggle's terms on serving from notebooks should be checked before use.

## Shape

```
Kaggle notebook (GPU)                         your machine / app
  vLLM OpenAI-compatible server :8000  <--  cloudflared quick tunnel  <--  OpenAICompatibleLLM
  (--api-key set, tool calling on)          https://<random>.trycloudflare.com/v1
```

## Steps (official flags only; see docs/integrations/openai-compatible.md)

1. Start a Kaggle notebook with a GPU accelerator. Check the current hardware options and
   weekly quota on Kaggle.
2. Install and start vLLM with tool calling enabled, for example for a Qwen2.5 model:
   `vllm serve <model> --enable-auto-tool-choice --tool-call-parser hermes --api-key <secret>`
   (for Llama 3.1/3.2 use `--tool-call-parser llama3_json`). Choose a model and quantisation
   that fit the GPU's memory.
3. Start a quick tunnel: `cloudflared tunnel --url http://localhost:8000`. Copy the printed
   `https://<random>.trycloudflare.com` URL.
4. In `.env` (never committed): `BRAIN=slm`, `SLM_BASE_URL=https://<random>.trycloudflare.com/v1`,
   `SLM_MODEL=<model id from /v1/models>`, `SLM_API_KEY=<secret>`.
5. Run the live smoke test: `pytest -m live tests/live`, then the scenario suite (M9).

## Known limits (from Cloudflare's and vLLM's docs)
- The quick-tunnel hostname changes each time a tunnel is created, so `SLM_BASE_URL` must
  be updated each session. The URL stops working when the process stops.
- Quick tunnels have no uptime guarantee, allow 200 in-flight requests (then 429), and do
  not support Server-Sent Events. The adapter does not stream, so the SSE limit does not
  affect it.
- vLLM's `--api-key` protects only `/v1`-style paths ("Do not rely on --api-key alone").
  Treat the tunnel URL as secret, and use synthetic data only.
- Kaggle sessions are time-limited; a restart is a cold start.

## Small-model shortlist (to be measured, not assumed)

Selection rules: tool calling must be supported by the server's parser (official lists
above), the model must handle Hindi and Hinglish, and it must fit a Kaggle GPU. Hindi
quality and tool-call accuracy are **measured** by the scenario suite (M9) under
`BRAIN=slm`, against the same suite under `BRAIN=llm`.

| Candidate | Why | Serve with | Watch out for |
|---|---|---|---|
| Qwen2.5-7B-Instruct | Listed under vLLM's `hermes` parser and llama.cpp native formats; strong general tool use | vLLM `--tool-call-parser hermes`, or llama.cpp `--jinja` with a GGUF quant | Hindi/Hinglish quality must be measured; a 7B model in fp16 is tight on a 16 GB GPU, so use a quantised build |
| Llama-3.1-8B-Instruct | vLLM's own tool-calling quickstart model; Meta lists Hindi among supported languages | vLLM `--tool-call-parser llama3_json` (with the template from vLLM's examples) | vLLM warns smaller Llama models often fail to emit tool calls; measure it |
| Qwen2.5-3B-Instruct or Llama-3.2-3B-Instruct | Fastest and cheapest; shows the floor | same parsers as above | Expect more tool-call failures; useful mainly for the cost comparison |
| An Indic model (e.g. Sarvam's) | Better Hindi/Indic language quality | only if its server template supports tool calls | Tool-calling support is not confirmed in the docs read; evaluate later |

Recommended order: start with **Qwen2.5-7B-Instruct (quantised)**, then Llama-3.1-8B-Instruct
as the comparison. Pick by measured pass rate, latency and cost, not by reputation.
