# B. Product and technology architecture, and the roadmap to 5 lakh outlets a day

Every figure is labelled with its source:
- **measured:** taken from this prototype's own logs, cited;
- **config:** a setting in the code;
- **vendor:** a published price or limit, from the contract notes in `docs/integrations/`;
- **assumption:** an input to be replaced by a real figure.

## 1. The stack

| Layer | Choice | Why |
|---|---|---|
| Voice interface | Browser over WebRTC (Pipecat SmallWebRTC, used as transport only, with a TURN relay); phone over Twilio Media Streams, or Exotel | One Voice Gateway serves every transport. The same test suite runs against all four (ADR-017). |
| Speech to text | Sarvam `saaras:v4`, streaming, `codemix` mode, `language_code=auto` | 10 Indian languages. The language of every sentence is detected (measured correct on all 10 and on Hinglish), so the retailer can move between any two. English words stay in Latin script, so code-mixed speech is understood (ADR-020). |
| Text to speech | Sarvam `bulbul:v4-flash`, streaming | Native voices per language; one spare socket is kept warm, so a reply starts in about 0.13 s (measured). |
| Language model | Claude Haiku 5.5 (via AICredits), with prompt caching and thinking off | Holds the conversation and calls tools. A provider-agnostic interface lets Gemini, OpenAI, Anthropic or a small local model be swapped in by config (ADR-019). Caching cut model cost by 75% (measured). |
| Conversation logic | A backend orchestrator with 20 bounded tools, guardrails and a per-call sentiment tracker | The model proposes; the backend decides. Identity, stock, prices, confirmation and submission are decided in code (ADR-001). |
| Recommendation engine | Deterministic rules over purchase history and live distributor stock | Explainable, testable and stock-aware (ADR-006); see C. |
| Data integration | PostgreSQL loaded from the workbook. A structured, idempotent order record goes to the distributor order-system adapter (mock until its schema is known). | Every submission carries an idempotency key, so a retry never duplicates an order (ADR-005, ADR-016). |
| Application | Python 3.12, FastAPI, one deployable (modular monolith) | Modules own their tables and talk through services, so any module can be extracted later (ADR-010). |

## 2. How a call flows

```mermaid
flowchart LR
  R[Retailer: phone or browser] -->|audio| GW[Voice Gateway<br/>buffer, VAD, barge-in]
  GW -->|PCM| STT[Sarvam STT]
  STT -->|transcript| ORC[Agent orchestrator]
  ORC -->|messages + tool specs| LLM[Language model]
  LLM -->|tool calls| ORC
  ORC -->|tools| BIZ[Retailer, catalogue, inventory,<br/>units, recommendations,<br/>orders, follow-ups]
  BIZ --> DB[(PostgreSQL)]
  BIZ -->|order record| OMS[Distributor OMS adapter]
  ORC -->|reply sentences| TTS[Sarvam TTS]
  TTS -->|audio| GW
  CMP[Campaign worker<br/>eligibility, priority, retries] -->|places call| GW
```

1. The campaign worker picks eligible retailers by need (see C) and places the call.
2. Each retailer turn: the gateway streams audio to speech recognition. When the retailer stops
   speaking, the orchestrator reads the per-turn signals (sentiment, identity, the language
   speech recognition heard) and asks the model for the next step. It then runs the tools the
   model asks for, applies the guardrails, and streams the reply to speech output sentence by
   sentence.
   **Language:** the model replies in the language the retailer just used and marks the reply
   with it. The backend checks that the language can be spoken and moves the voice and the
   recogniser on that same reply, so a change of language never takes an extra turn and adds
   no model call (ADR-015 amendments, 2026-12-10; settings `LANGUAGE_FOLLOWS_MODEL` and
   `SARVAM_STT_AUTO_LANGUAGE`).
3. **Barge-in:** speech from the retailer clears playback at once. Only sentences played in full
   count as heard, so an unheard read-back can never be confirmed (ADR-013).
4. **The order:** a draft is built, validated against live stock, read back, confirmed and
   submitted to the distributor adapter. Then the call ends with an outcome.
   - Disconnects, model failures and an order system that does not answer each have a defined,
     tested path (M12).

## 3. Measured latency (browser voice, 183 turns, `docs/implementation/m11-latency-baseline.md`)

| Stage | p50 | p95 |
|---|---|---|
| Speech recognition final | 81 ms | 192 ms |
| Language model (all steps of a turn) | 2.49 s | 7.30 s |
| Backend tools | 6 ms | 111 ms |
| Speech output first audio | 127 ms | 586 ms |
| **Retailer stops speaking → agent audio** | **2.84 s** | **8.24 s** |
| Barge-in (gateway stop) | 0–1 ms | — |

- **Where the time goes:** the model is about 88% of response time. Turns that update an order
  take 3–4 model steps.
- **Target:** the 2.5 s first-audio target is met on 41% of replies.
- **Closing the gap:** an acknowledgement spoken while tools run, fewer steps per turn, and a
  faster first step (roadmap, section 5).

## 4. Capacity model for 5 lakh outlets a day

The target can mean 5 lakh **call attempts** or 5 lakh **connected conversations** (open
decision D-14). Both are modelled below.

**Inputs:**

| Input | Value | Source |
|---|---|---|
| Calling window | 8 hours | assumption (workbook windows are 10:00–19:00 slots) |
| Connected call length | p50 134 s; order calls p50 165 s, p90 224 s | measured, 19 voice calls |
| Agent turns per order call | 8.5 | measured |
| Model steps per turn | about 2.2 (2.49 s per turn at about 1.1 s per step) | measured |
| Answer rate | 60% | assumption (the demo's 80% is not representative) |
| Peak-to-average factor | 1.5 | assumption |

**Arithmetic:**

| | 5 lakh attempts | 5 lakh connected |
|---|---|---|
| Attempts per second (average) | 500,000 / 28,800 = **17.4** | 17.4 / 0.6 = **28.9** |
| Connected calls per second | 17.4 × 0.6 = **10.4** | **17.4** |
| Concurrent conversations (average, × 134 s) | **1,400** | **2,330** |
| Concurrent conversations at peak (× 1.5) | **2,100** | **3,500** |
| Model requests per second (connected/s × 8.5 turns × 2.2 steps) | **195** | **325** |
| Speech streams open at peak (STT + TTS per call) | **2 × 2,100** | **2 × 3,500** |

**What this implies:**
- **Speech is the first hard limit.** Sarvam's pay-as-you-go limit is 150 requests a minute each
  for STT and TTS (vendor). An enterprise agreement for several thousand concurrent streams, or a
  second speech provider behind the existing adapter (NFR-42), is a precondition.
- **The model:**
  - 195–325 requests a second needs provider rate limits sized for it, or a direct enterprise
    account instead of a gateway;
  - prompt caching already keeps the repeated system prompt cheap;
  - a small model for routine turns (the `BRAIN=slm` switch exists) cuts both cost and latency.
- **Telephony** needs 2,100–3,500 concurrent channels at peak, plus ringing time for unanswered
  attempts. This calls for an Indian carrier-grade provider (Exotel or similar). Twilio was used
  only to demo the phone path.
- **The application tier is stateless per call.**
  - One browser call costs about a fifth of a CPU core (measured, S4), mostly media handling.
  - At 3,500 concurrent calls, that is about 700 cores of voice gateway, spread horizontally.
  - Business logic per turn is milliseconds (tools p50 6 ms).
- **The queue:** today a durable Postgres queue (`call_jobs`, leases, `SKIP LOCKED`) handles
  29 attempts a second comfortably. At national scale it moves to a managed queue (Redis
  Streams, SQS or Kafka), split by region and language, so each language's speech capacity is
  scheduled separately.

**Variable cost per connected order call:**

| Item | Per call | Source |
|---|---|---|
| Speech to text, 2.75 min × ₹0.49 | ₹1.35 | vendor price × measured length |
| Text to speech, about 1,125 characters × ₹2 per 1,000 | ₹2.25 | vendor price × measured agent speech per order call |
| Language model, $0.013 for 6 cached conversations, at an assumed ₹85/$ | about ₹0.20 | measured. A lower bound: text scenarios are shorter than voice order calls. |
| Telephony, per minute × 2.75 | set `COST_PER_CALL_MINUTE_INR` | assumption; carrier quote needed |
| **Speech and model** | **about ₹3.8** | |

**Cost per order** = cost per connected call ÷ conversion rate. At an assumed 30% conversion,
speech and model alone are about ₹12.7 per order, before telephony. The Reports page computes
cost per order from configured rates on live data (M14).

## 5. Roadmap to 5 lakh outlets a day

| Phase | Scale | What changes |
|---|---|---|
| **0. Prototype (now)** | one machine, browser and a phone test | Everything above, 977 automated tests, CI on every change. |
| **1. Pilot** | one region, 1–2 languages, about 1,000–5,000 retailers a day | Real distributor OMS schema and acknowledgements (D-3). Carrier telephony with consented numbers. Inventory reservation at confirmation. Agent supervisors watching the Reports page. Measure answer rate, conversion and order value against human telecallers on matched retailer groups. |
| **2. Multi-region** | several states, 5–6 languages, about 50,000 a day | Horizontal voice gateways behind a load balancer. Managed queue split by region and language. Enterprise speech and model limits. Latency work: spoken acknowledgement during tools, fewer model steps, a small model for routine turns. Language lexicons reviewed by native speakers. |
| **3. National** | 5 lakh a day, all workbook languages | Capacity from section 4 with headroom. Per-language speech capacity scheduled with the call windows. A second speech provider for resilience. Recommendation tuning from measured acceptance. Recording and consent policy, data retention and audit trails (E). |

Scaling **across languages** costs little in code: the language manager, the word lists and the
speech adapters are all per language, and adding one is configuration plus review by a native
speaker. Scaling **across geographies** is mainly telephony, distributor integration and calling
windows, all of which are modelled per retailer and per distributor already.
