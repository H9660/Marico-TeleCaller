# M11 latency baseline: browser voice calls

**What:** per-stage timing of real browser voice calls (plan M11 acceptance, NFR-02), with first
audio measured against the proposed 2.5 s target and barge-in against 500 ms.

**Data:** every voice turn recorded in `voice_turns` on 2026-12-09 and 2026-12-10, from the
owner's live calls on the Docker app:
- 183 turns over 27 calls: 26 greetings, 104 replies played in full, 62 interruptions;
- Hindi, English, Gujarati and Bengali;
- browser WebRTC through the local TURN relay;
- Sarvam streaming speech-to-text and text-to-speech;
- Claude Haiku 5.5 via AICredits, with prompt caching and thinking off.

The query is at the end, so the figures can be recomputed.

**Voice orders (acceptance):** 9 voice calls ended with a submitted order, in Hindi (6),
English (1), Gujarati (1) and Bengali (1).

## Per stage, replies played in full (n = 104)

| Stage | What it measures | p50 | p95 |
|---|---|---|---|
| `stt_final_ms` | retailer stops speaking → final transcript | 81 ms | 192 ms |
| `model_ms` | time waiting for the model, all steps of the turn | 2,492 ms | 7,300 ms |
| `tool_ms` | backend tools, all calls of the turn | 6 ms | 111 ms |
| `reply_first_ms` | final transcript → first sentence of the reply | 2,609 ms | 7,972 ms |
| `tts_first_audio_ms` | first sentence sent → first audio back | 127 ms | 586 ms |
| **`first_audio_out_ms`** | **retailer stops speaking → first audio sent** | **2,844 ms** | **8,241 ms** |

**Greeting** (`first_audio_out_ms` when the call opens, n = 26): p50 1,766 ms, p95 2,879 ms.

## Against the targets

- **First audio ≤ 2.5 s:** met on 43 of 104 replies (41%). The target is **not met** at
  p50 (2.84 s) or at p95 (8.24 s).
- **Barge-in ≤ 500 ms:** the gateway's own stop, from the recogniser's speech-start event to
  playback cleared, is 0–1 ms on all 62 interruptions. End to end, the stop is dominated by
  detecting the speech: Sarvam's `vad.speech_start` took p50 388–434 ms (max 638 ms) in spike S2
  (`docs/integrations/sarvam.md`). The estimated stop is therefore about 0.4 s typically, under
  500 ms. The acoustic end-to-end time on a real call was not measured.

## Where the time goes

- **The model is about 88% of first-audio time at p50.**
  - Speech recognition (81 ms), tools (6 ms) and speech output (127 ms) together are about
    0.2 s.
  - The model's time grows with the steps a turn takes: one step is about 1–1.25 s on this
    provider (S1 measurement).
  - Turns that look something up, update the order and validate it make 3–4 steps before
    replying; 57 of the 104 turns used tools.
  - 12 turns waited over 5 s for the model.
- **The greeting is faster** (p50 1.77 s): it is one model step with no tools.

## What would bring the reply under 2.5 s (not done in M11)

1. **Speak a short acknowledgement while the tools run**, e.g. "Ji, ek second". First audio
   then no longer waits for the whole tool loop. The orchestrator already sends sentences as
   they come.
2. **Fewer model steps per turn:** e.g. validate the order inside `update_order_draft` for the
   common case, so a change and its read-back take one step less.
3. **A faster model or provider for the agent's first step**, measured with the same query
   (ADR-019's switch exists).

These belong to M15 (demo) and production planning, not to M11's scope.

## Query

```sql
with r as (
  select * from voice_turns
  where transport = 'BROWSER' and not opening and not interrupted
)
select percentile_cont(0.5)  within group (order by first_audio_out_ms),
       percentile_cont(0.95) within group (order by first_audio_out_ms)
from r;  -- likewise for each stage; barge_in_stop_ms over turns where interrupted
```
