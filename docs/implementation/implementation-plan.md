# Implementation Plan — Marico AI General Trade Telecalling Agent

**Status:** Draft for review
**Version:** 0.4 (owner decisions of 2026-12-08 applied, including D-4, D-7 and angry-retailer handling; see §7.0)
**Date:** 2026-12-08
**Inputs:** `Marico_Candidate_Challenge (002).pdf`, `functional_requirements.md`, `non_functional_requirements.md`, `architecture.md`, `ADR.md`, `api_design.md`, `Marico_Synthetic_Data.xlsx`

This plan does not change any architectural decision. Where documents conflict with each other or with the supplied data, the conflict is listed in §7 with the default this plan will follow until the owner decides.

---

## 1. Summary

We will build a **modular monolith** (Python/FastAPI and PostgreSQL, per ADR-010/011). It runs an outbound sales conversation as a streaming **STT → LLM → TTS** pipeline (ADR-012). Audio arrives on two paths that share one **Voice Gateway** and one **Agent Orchestrator**: the browser over **WebRTC** (via LiveKit or Pipecat), and the phone through **Exotel's bidirectional WebSocket** stream (§5.1). All business truth stays in backend services: retailer identity, inventory, units, order state, confirmation and submission (ADR-001/003/004/005). The LLM (Gemini, per NFR §10) interprets speech and calls a small set of bounded tools.

Delivery is ordered so that the riskiest business correctness work comes first and can be tested without any voice or LLM: data, units, orders and inventory. Next comes a **text-channel agent**, which makes the `Call_Scenarios` suite runnable. Voice comes after that, then telephony.

Critical path to a demo: **M1 → M2 → M3 → M4 → M5 → M8 → M9 → M11**.

---

## 2. Document and decision status

**All 18 ADRs are Accepted** (owner decision, 2026-12-08) and are binding for this plan. Notes that still apply:

| ADR | Title (short) | Note for implementation |
|---|---|---|
| 002 | `Call_Scenarios` are tests, not tools | The workbook sheet (19 scenarios) is ground truth (§7.0) |
| 004 | Backend order state machine | Has gaps; see C-8 |
| 007 | Colloquial units via explicit catalogue mappings | No conversions in the data; the agent clarifies (§7.0) |
| 013 | Interrupted output treated as unplayed | Context text is ambiguous; see C-9 |
| 014 | Design for 500k/day; Exotel AgentStream | The Exotel decision is embedded here; see C-6 |
| 016 | Internal order format + distributor mapping | Binding for the *internal* format; the external schema is unknown (C-4) |
| 017 | WebRTC (browser) + Exotel WebSocket (phone) behind one Voice Gateway | Summarised in §5.1; browser transport Pipecat (D-16, amendment 2026-12-08) |
| 018 | Per-turn retailer sentiment with backend-enforced de-escalation | Implemented in M6 (selling pause, cooldown) and M8 (tracker, policy); scenarios EX01–EX03 |

The open items that remain after acceptance are listed at the end of `ADR.md` and mapped to milestones in §7.2.

---

## 3. What the prototype must demonstrate

From the challenge (Part B, §4, §6, §7). These are the plan's top-level acceptance targets:

1. An end-to-end outbound conversation: initiate → identify → converse in the preferred language → discover need → recommend → capture → validate → read back → explicit confirm → structured order record.
2. Exception handling: objection, callback, complaint, human escalation.
3. Live handling of the six surprise scenarios: Hindi→English switch, out-of-stock request, previous-order complaint, mid-way quantity change, "10 boxes vs 10 pieces", and refusal with agreement to a callback.
4. Written deliverables B–E: architecture, a 5 lakh/day scale roadmap, business logic (when to call / what / how much / when to cross-sell / when to escalate), business impact, and the production roadmap.

The evaluation weights a *functioning agent* over UI polish ("A visually impressive interface should not compensate for a non-functional agent"). The UI is therefore kept minimal and functional.

---

## 4. Module map (modular monolith)

One deployable FastAPI application. Each module exposes a `service` interface (plain Python functions or classes with typed Pydantic I/O). Modules do not read each other's tables. The agent reaches business modules **only through the tool registry**.

| Module | Responsibility | Requirements / ADRs | Depends on |
|---|---|---|---|
| `core` | Config (env), DB session, clock (real current date at runtime, injectable/pinned in tests — D-4), ID generation, error model, structured logging, correlation IDs | NFR-28, 34–36, 40 | — |
| `ingestion` | Load the workbook into PostgreSQL idempotently; data-quality report | §4 business rules, NFR-41 | `core` |
| `scenarios` | Test-scenario catalogue: workbook `Call_Scenarios` + project-authored `EX` scenarios in `call_scenarios` (source-tagged). Never read by the runtime agent. | FR-17, ADR-002 | `core` |
| `catalogue` | Products, pack sizes, prices; spoken-name → SKU candidate resolution | FR-06, FR-09, CS12 | `core` |
| `retailers` | Profile, preferences, distributor mapping, purchase history, context bundle | FR-02, FR-07, NFR-04 | `core` |
| `inventory` | Mapped-distributor stock lookup, quantity check, revalidation, (simulated) allocation on submit | FR-10, ADR-008 | `core`, `retailers` |
| `units` | Numeral lexicon (e.g. "das" = 10), unit aliases, SKU-specific conversion, clarification signals | FR-09, ADR-007 | `catalogue` |
| `orders` | Draft, versioned state machine, validation, pricing (billing price), confirmation, idempotent submission, canonical order record, distributor adapter (mock OMS) | FR-11–13, ADR-004/005/016 | `catalogue`, `inventory`, `units` |
| `recommendations` | Replenishment scoring, suggested quantity, cross-sell/upsell, out-of-stock alternatives, reason codes | FR-07, FR-08, ADR-006 | `retailers`, `catalogue`, `inventory` |
| `campaigns` | Campaigns, eligibility (DND, window, due-ness), call attempts (max 3), call sessions, durable job table, worker, outcomes | FR-01, FR-16, ADR-003/009 | `retailers` |
| `followups` | Callbacks (date+time), escalations, do-not-call updates, market-insight notes | FR-14, FR-15, CS16, CS19 | `campaigns` |
| `language` | `LanguageManager`: per-call language state, detection, switching policy | FR-03, ADR-015 | `core` |
| `agent` | Conversation state, policy/prompts, LLM adapter (Gemini), tool registry, guardrails, transcript, `SentimentTracker` + de-escalation policy | FR-04, FR-19, ADR-001/002/013/018 | All business modules (via tools), `language` |
| `voice` | **Voice Gateway**: audio sessions, buffering, format conversion (resampling/codec), VAD/turn detection, interruptions (barge-in), latency timing. Two transports behind one interface: **browser WebRTC** (via LiveKit or Pipecat) and **Exotel WebSocket** (Exotel message protocol and audio format handled here). Provider-neutral STT/TTS adapters (Sarvam candidate, over WebSockets where supported). | FR-04, ADR-012/013, NFR-01–05/10/42, §5.1 | `agent` |
| `telephony` | Exotel **call control** only: outbound call initiation, webhooks (signature, dedupe), provider-call-ID → session mapping. Media is not handled here; it goes to the Voice Gateway's Exotel transport. | FR-01, ADR-014 | `campaigns`, `voice` |
| `analytics` | Campaign/call metrics and filters (SQL over Postgres) | FR-18, NFR-37 | read-only over other modules' data |
| `api` / `web` | HTTP routers; minimal operator/demo page | api_design.md | services |

**Dependency rules** (checked in review; optionally enforced later with an import-lint test):

- `agent` imports only the `tools` facade, never repositories or SQL.
- `voice` and `telephony` never import business modules; they talk to `agent` only.
- Tool schemas shown to the LLM **never take `retailer_id` or `distributor_id`**. Both are injected from the server-side call session (ADR-003, NFR-25).

---

## 5. External integrations

None of these contracts are written down in the repo docs. **No adapter is built against an assumed wire format.** Each integration gets a spike whose output is a short contract note under `docs/integrations/`, written from the provider's official documentation, before its adapter milestone starts. Every adapter has an in-repo **fake** with the same interface, used by all automated tests.

| Integration | Role | What the docs fix | Unknown / to confirm in spike | Isolation | Spike |
|---|---|---|---|---|---|
| **Gemini API** | LLM: intent, entities, tool selection, verbalisation | "Initially use Gemini API" (NFR §10); STT→LLM→TTS, not native speech-to-speech (ADR-012) | Model choice; function-calling behaviour; streaming time-to-first-token; Hindi/Hinglish quality; rate limits; cost | `LLMAdapter` (send messages + tools, stream text, cancel) | S1 |
| **Sarvam** (candidate) | Streaming STT, TTS, language metadata | Candidate only, "subject to a proof of concept" (arch §4.3, ADR-012) | WebSocket streaming APIs (preferred per ADR-017) and which features have them; language coverage (the data has **10 languages**, incl. Assamese and Odia); confidence/language-ID fields; TTS cancellation; latency; cost | `STTAdapter`, `TTSAdapter`, `VAD` | S2 |
| **Exotel** | Outbound PSTN call + bidirectional media | AgentStream WebSocket + Voicebot applet (ADR-014); webhooks to `/webhooks/telephony/events` (api_design §5) | Call-initiation API, media frame format/codec/sample rate, event names, signature scheme, sandbox/approved numbers, concurrency limits. The ADR-014 link is mangled. | `TelephonyAdapter` (call control, webhooks) in `telephony`; `ExotelTransport` (bidirectional WebSocket audio) in the Voice Gateway | S3 |
| **Distributor OMS** | Destination of confirmed orders | Internal order format sample (ADR-016); minimum PDF fields | **Entire external schema and transport** (FR open question left unanswered) | `DistributorOrderAdapter`. The prototype implementation is a **mock OMS** that persists the canonical record and returns an ack. | none (blocked on owner) |
| **LiveKit or Pipecat** | Browser WebRTC media transport, connection setup, STUN/TURN | WebRTC for the browser path (ADR-017) | **Which of the two** (D-16); whether it runs inside the FastAPI process; how raw audio frames are exposed to our gateway; hooks for stopping playback; TURN needs outside localhost; Windows dev support; licence/cost | `BrowserTransport` interface in the Voice Gateway | S4 |
| **Browser** | Prototype "call" (mic/speaker) | WebRTC via the chosen framework (§5.1) | — | Minimal client page using the framework's browser SDK | S4 |

### 5.1 Voice transport decision (ADR-017, accepted 2026-12-08; resolves D-7)

Two audio paths share one Agent Orchestrator:

1. **Browser.** The browser streams microphone audio to the backend over **WebRTC** and receives the generated speech back. **LiveKit or Pipecat** manages real-time media transport, connection establishment and STUN/TURN. Streaming is low-latency and bidirectional.
2. **Telephone.** **Exotel's bidirectional WebSocket audio streaming** carries the customer's audio in and the generated speech out over the live call. No WebRTC on this path. Exotel-specific audio formats and WebSocket messages are handled in the **Voice Gateway**.
3. **Common backend.**
   - The Voice Gateway owns audio sessions, buffering, format conversion and interruptions.
   - STT/TTS providers (e.g. Sarvam) are reached over WebSockets where supported.
   - The LLM is called through streaming APIs, so responses are generated incrementally.
   - Both paths route to the same Agent Orchestrator.
   - Conversation management, language detection, product/inventory lookups and order processing stay internal modules of the monolith. None is deployed as a separate microservice.

Implementation guardrails that follow from this decision and from ADR-001/010:

- **LiveKit/Pipecat is used for transport only.** Both are full voice-agent frameworks with their own pipelines, LLM integration and interruption handling. Per the decision, interruptions belong to our Voice Gateway, and conversation and business logic belong to our orchestrator. Their LLM/tool/agent features are not used for business behaviour. Reusing their VAD or turn detection *inside the gateway* is allowed if S4 shows it saves effort, but it stays behind our interfaces.
- **One gateway, two transports.** `BrowserTransport` (WebRTC) and `ExotelTransport` (WebSocket) each turn their wire format into the same internal audio frames and control events (start, audio, stop, hang-up), and back. Everything downstream of the gateway (STT, turn handling, barge-in, orchestrator, TTS) is transport-agnostic and tested once.
- **Exotel's wire format is not guessed.** `ExotelTransport` is built only from the S3 contract note.
- **Deployment stays one deployable where possible.** S4 must show whether the chosen framework runs inside the FastAPI process. LiveKit needs a LiveKit server (self-hosted or LiveKit Cloud) as external media infrastructure; that is acceptable as a provider, like Exotel, but our code stays in the monolith. If either option forces business modules into a separately deployed service, it conflicts with ADR-010 and must be flagged before adoption.

---

## 6. Synthetic data findings

Profiled from `docs/Marico_Synthetic_Data.xlsx`. These facts drive several decisions below.

| Sheet | Rows | Notes |
|---|---|---|
| Retailer_Master | 100 | IDs `R001–R100`; 10 distributors `D001–D010` × 10 retailers each; 10 languages (Hindi 30, Tamil 15, Gujarati/Marathi/Telugu 10, Kannada/Malayalam/Bengali/Odia/Assamese 5); segments `Low/Medium/High/Rural / Semi-urban`; `Synthetic_Contact_ID` = `TEST-0001…` (not phone numbers) |
| Product_Master | 20 | `P001–P020`; `Selling_Unit` ∈ {piece, 1-litre pack, 5-litre pack, sachet}; extra column `MOQ_Units` (all = 1); **no box/carton/case conversion anywhere** |
| Purchase_History | 1,000 | Exactly 10 SKUs per retailer, **one row per retailer-SKU** (a summary, not a transaction log); dates 2026-10-06..2026-11-13; `Order_Date + Days_Since_Last_Order` = **2026-11-20** for every row |
| Distributor_Inventory | **200** (README says 100) | Full 10 × 20 grid; 141 Available / 43 Low stock / 16 Out of stock (all 16 have 0 units; status and quantity are consistent); all `Last_Updated` = 2026-11-20 |
| Retailer_Preferences | 100 | Language matches Retailer_Master for all rows; calling windows are 2-hour IST strings; `Cross_Sell_Opportunity` has 5 categorical values; **DNC = Yes for R001, R025, R082** |
| Call_Scenarios | **19** (`CS01–CS19`; PDF and README say 20) | Columns are only ID / Name / Setup / Expected behaviour / Pass criteria. **No retailer, initial data, utterances, or expected tool calls.** |

No blanks, no orphan foreign keys, and no duplicate keys were found.

---

## 7. Conflicts, gaps and assumptions

### 7.0 Resolved by the owner (2026-12-08)

| # | Item | Resolution | Docs updated |
|---|---|---|---|
| C-1 | Box/carton conversion was said to be in `Selling_Unit`, but the workbook has none | **The agent clarifies with the retailer.** For box/carton/case/peti it asks for the quantity in the SKU's selling unit. If the retailer states the pack content, the backend multiplies and the result is read back. That mapping is per-call only and never stored. No conversion table is built. | ADR-007, FR-09 (+ open-question answer), api_design §9 `resolve-unit` |
| C-2 | `api_design.md` used non-workbook ID/value formats | **Workbook formats everywhere**: `R001`, `D001`, `P001`, `Hindi`, `Kirana`, `Low`, `piece`. Language is mapped to a code (e.g. `hi`) only inside the `language` module. | api_design (all examples) |
| C-3 | The PDF "Sharma ji" retailer (R001) is DNC | Illustrative only; no action. Demo retailers are still chosen from eligible rows. | — |
| C-10 | Tools missing for CS12/15/16/19 and FR-08; no "add more" semantics | Tools added: `find_products`, `record_recommendation_response`, `set_do_not_call`, `record_market_insight`, `end_call`. `update_order_draft` gets `mode: set|add` (backend computes "add"). PUT requires `expected_version`. Endpoints back each tool; no tool argument carries `retailer_id`/`distributor_id`. | api_design §7, §10, §12, §13 |
| C-11 | Scenario count: 19 in the sheet vs 20 in the PDF/README | **The `Call_Scenarios` sheet is ground truth** (CS01–CS19). The PDF surprise scenarios are tested in addition. | ADR-002, FR-17 |
| D-1 | ADR acceptance | **All ADRs accepted.** | ADR.md header + open-items list |
| D-2 | Box/case conversion source | Same as C-1 | — |
| — | Angry/abusive retailer handling | **Per-turn sentiment tracking (`CALM`/`IRRITATED`/`ANGRY`/`ABUSIVE`) with backend-enforced de-escalation**: selling pauses at `IRRITATED`, apology and options at `ANGRY`, escalation for persistent anger or abuse, a cross-sell cooldown, and no change to order state. New project scenarios `EX01`–`EX03` stored with the workbook scenarios in `call_scenarios`; the supplied workbook is not edited. | ADR-018 (new), ADR-002 amendment, FR-08/15/16/17/18/19 (FR-19 new), NFR-48–50, architecture §4.4/§4.6/§5.6, api_design (`report_sentiment`, sentiment-events, `SELLING_PAUSED`, escalation reasons) |
| D-4 | As-of date for recency calculations | **Use the current date.** `days_since_last_order` = today (IST) − `Order_Date`; the stored `Days_Since_Last_Order` column (relative to 2026-11-20) is not used at runtime. The clock stays injectable, so tests pin a fixed date. Consequences are in A-9, A-10 and D-15. | Plan only |
| D-7 | Browser audio transport | **WebRTC via LiveKit or Pipecat for the browser; Exotel bidirectional WebSocket for phone; one shared Voice Gateway and Agent Orchestrator** (§5.1). The LiveKit vs Pipecat choice: Pipecat (D-16, decided 2026-12-08). | **ADR-017** (accepted); plan §5.1 |
| — | Demo channel (2026-12-09) | **The demo is browser-based voice.** Exotel phone calls (M13) are integrated later and are not on the demo path. Next demo work: rebase M11 on `main`, a page to start a call, then the first live Hindi/English voice calls. | Plan only (consistent with the §9 risk row) |

### 7.1 Open conflicts (document vs document, or document vs data)

| # | Conflict | Sources | Default in this plan (until decided) |
|---|---|---|---|
| C-4 | **Order format:** the ADR-016 sample (`product_id`, `unit: packets/cartons`, `delivery_date`) lacks the PDF-mandated `distributor_id`, `order_value`, `confirmation_status`. "cartons" also contradicts ADR-007 canonical units, and nothing in the FRs captures a delivery date. | PDF Part D, ADR-016, FR-13, FR-09 | Canonical internal record = superset satisfying the PDF (see M5). `unit` = SKU `Selling_Unit`. `delivery_date` is nullable and not asked for unless D-3 says otherwise. The external payload waits for the OMS schema. |
| C-5 | **Redis and an event bus** appear in the architecture diagram; ADR-010/011 say add Redis only when justified and queues "as scale demands". NFR-45 still requires durable campaign jobs. | arch §3, ADR-009/010/011, NFR-45 | No Redis in the prototype: active session state is in-process, and business state lives in Postgres. Durable jobs use a **Postgres job table** (`FOR UPDATE SKIP LOCKED`), which keeps ADR-009's async separation without new infrastructure. |
| C-6 | **Exotel decision is embedded in ADR-014 (the scale ADR)**, its doc link is corrupted, and FR-01 links only a pricing page. | ADR-014, FR-01, arch §7 | Treat Exotel as the intended provider but not contract-ready. Recommend moving it into its own ADR after spike S3. |
| C-7 | **Disconnect persistence:** FR-16 says persist call metadata and outcomes; NFR-17 says that with insufficient data "it should not be persisted". | FR-16, NFR-17 | Always persist the **call record and outcome** (e.g. `DISCONNECTED`). Never persist an ambiguous fragment as an order line, and never confirm or submit. An open draft is closed as not-submitted (see C-8). |
| C-8 | **Order state machine gaps:** `EMPTY` exists in ADR-004, but the create-draft API returns `DRAFT`. There is no transition for stock changing at submission (ADR-008 says "submission failure requiring retailer confirmation of a revised order"), no change after `CONFIRMED`, and no disconnect/abandon state. | ADR-004, arch §6, api_design §9 | Implement ADR-004's states exactly. Create returns `EMPTY`. A stock change at submit → `FAILED` with `INSUFFICIENT_STOCK`, after which the agent builds a **new draft version** that needs a new read-back. Disconnect → `CANCELLED` with `reason=DISCONNECTED`. Any extra states (e.g. `REQUIRES_REVALIDATION`, which the architecture permits) are added only with owner approval. |
| C-9 | **ADR-013 context vs decision:** the context talks about not storing *customer* audio up to a barge-in; the decision is about *agent* output being unplayed. | ADR-013 | Implement the decision: agent text that was not played is not treated as heard. The prototype stores **no raw audio** at all (ADR-011 makes it optional), so the customer-audio point is satisfied trivially. |
| C-12 | **`api_design` passes `retailer_id` in request bodies** (`/recommendations`, `/callbacks`, `/escalations`) alongside `call_session_id`, while ADR-003 says identity comes from the session. | api_design §8, §10, ADR-003 | Derive from the session. If `retailer_id` is supplied it must match the session, otherwise `CALL_SESSION_NOT_FOUND`/403. |

### 7.2 Missing information: decisions needed from the owner

| # | Question | Blocks | Proposed default if no answer |
|---|---|---|---|
| D-3 | Distributor order schema and transport; is `delivery_date` required, and from where? | Real OMS integration (post-prototype) | Mock OMS; `delivery_date = null` |
| D-5 | "When to call" rule (a challenge deliverable). FR-01 only says "eligible". | M7 | See M7 proposed rule |
| D-6 | Calling-window enforcement in demos (windows are 10:00–19:00 IST slots). May an operator "call now" outside the window? DND is never overridable. | M7 | Operator override for window only, logged |
| D-8 | Languages in scope for the demo; fallback when STT/TTS doesn't support a retailer's language (e.g. Assamese) | M10, M11 | **Decided 2026-12-08.** S2 confirmed STT and TTS for Hindi, English, Tamil, Gujarati, Marathi, Telugu, Kannada, Bengali, Malayalam and Odia. Assamese: STT only, no TTS, so Assamese retailers are offered Hindi or English and the choice is recorded. |
| D-9 | May the agent quote the distributor billing price to a retailer, or MRP only? (FR-06 "subject to applicable business rules": no rules are given) | M8 | Quote MRP and order value; billing price used only for totals. Confirm. |
| D-10 | Transcript retention: store text transcripts in the prototype? (NFR-31, ADR-011) | M8 | Text transcripts in Postgres behind `STORE_TRANSCRIPTS` (default on for the demo); no audio |
| D-11 | Callback without a time, or "after 5 PM" (CS02). FR answer: date+time field only. | M7 | Agent must obtain or confirm a concrete date+time; relative phrases are resolved by the backend against the IST clock and read back |
| D-12 | Does a submitted prototype order decrement the stock snapshot? | M5 | Yes: decrement inside the submit transaction with a row lock (simulated allocation), so a second order in the same demo cannot exceed stock. The snapshot origin is kept for audit. |
| D-13 | Real Exotel test numbers: who consents, and where is `Synthetic_Contact_ID` mapped to a real test number? | M13 | Mapping only in env/secret config, never in the DB or repo |
| D-14 | Meaning of "500,000 outlets/day": attempts or connected calls (ADR-014) | M15 | Model both |
| D-15 | **Inventory staleness**, raised by D-4. FR-10 says to act on "insufficient or stale" inventory. With the current date as the reference, every snapshot (`Last_Updated` 2026-11-20) is already 18+ days old and grows older daily, so any staleness threshold would make all stock unorderable. | M3, M5 | No staleness threshold in the prototype. The snapshot is treated as current stock (the workbook README calls it "the current synthetic stock snapshot"). `snapshot_at` is still returned and logged, and revalidation at submit still happens. A configurable `INVENTORY_MAX_AGE_DAYS` is left unset. |
| D-16 | **LiveKit or Pipecat** for browser WebRTC (§5.1) | M11 | Leaning **Pipecat**, if S4 confirms it can serve browser WebRTC from inside our Python process without an extra media server. That keeps one deployable (ADR-010). LiveKit is the fallback if Pipecat's WebRTC proves unreliable; it needs a LiveKit server (self-hosted or Cloud). **Decided 2026-12-08: Pipecat** (ADR-017 amendment), after S4 confirmed it runs in-process. It needs Linux (Docker or WSL) on the Windows dev machine and a TURN relay for Docker Desktop. See `docs/integrations/webrtc.md`. |

### 7.3 Working assumptions adopted by this plan (all reversible)

- A-1. Time zone for all windows and callbacks is IST (`Asia/Kolkata`).
- A-2. Quantity is always an integer count of the SKU's `Selling_Unit`, ≥ `MOQ_Units`.
- A-3. "N litres" for a litre-packed SKU converts to packs only when the SKU is resolved and N divides evenly by the pack size. Per the workbook README, "Saffola Gold, 10 litres" with no pack mentioned → P006 × 10. The read-back says "10 one-litre packs" so the retailer can correct it. If history or the utterance points to 5 L packs, the agent asks.
- A-4. "Dozen/darjan" is a numeric multiplier (12), not a pack mapping. Box/carton/peti are pack units and always need clarification (C-1, resolved).
- A-5. Identity check before any personalised disclosure: the greeting confirms the shop/owner name first. If the person denies being the retailer, no history is disclosed (CS15) and the call ends with outcome `WRONG_PERSON`.
- A-6. Never offer, promise or apply a discount (CS08). Discount requests are declined politely and may be escalated as `UNSUPPORTED_REQUEST`.
- A-7. At most **one** cross-sell/upsell suggestion per call (FR-08 "limited", CS14 "one relevant"), offered after the primary lines and before read-back, and never during a complaint, callback or "busy" flow.
- A-8. Max 3 call attempts, configurable by env (ADR-003, arch §4.1).
- A-9. With the current date (D-4), recency values grow every day. As of 2026-12-08 every SKU is at least 25 days since its last order, so far more SKUs cross the "due" threshold than the stored column suggests, and the ranking (not the threshold) does most of the work. Thresholds in M6/M7 are calibrated against the live date and stay in config.
- A-10. Runtime uses the real clock. Every automated test pins the injected clock to a fixed date, so results stay deterministic (NFR-41). Golden files record that pinned date.

---

## 8. Milestones

Sizes are relative effort (S ≈ ½–1 day, M ≈ 1–3 days, L ≈ 3–5 days) for one engineer and are only indicative.

```mermaid
flowchart LR
    S[M0 Spikes and decisions] --> M8
    S --> M11
    S --> M13
    M1[M1 Skeleton] --> M2[M2 Data and ingestion]
    M2 --> M3[M3 Catalogue, context, inventory]
    M3 --> M4[M4 Units and quantities]
    M4 --> M5[M5 Orders]
    M3 --> M6[M6 Recommendations]
    M2 --> M7[M7 Campaigns, sessions, follow-ups]
    M5 --> M8[M8 Text-channel agent]
    M6 --> M8
    M7 --> M8
    M8 --> M9[M9 Scenario suite]
    M8 --> M10[M10 Language manager]
    M8 --> M11[M11 Voice Gateway and browser WebRTC]
    M10 --> M11
    M11 --> M12[M12 Reliability and failure modes]
    M11 --> M13[M13 Exotel WebSocket transport and call control]
    M7 --> M14[M14 Reporting and console]
    M9 --> M15[M15 Deliverables and demo]
    M12 --> M15
```

M6 and M7 can run in parallel with M4/M5. M8 can start once M5 is done, with M6/M7 tools stubbed and added as they land.

---

### M0 — Spikes and owner decisions (S–M, throwaway code only)

**Goal:** remove unknowns that would otherwise force us to invent contracts.

- **S1 Gemini:** streaming responses with function calling over the 18 tools; Hinglish prompts; time-to-first-token; cancelling a stream mid-generation.
- **S2 Sarvam:** WebSocket streaming STT/TTS for Hindi and English (plus whatever other languages are available); which features are WebSocket vs REST only; language-ID/confidence fields; TTS stop/cancel; input/output audio formats and sample rates; latency.
- **S3 Exotel:** read the AgentStream / bidirectional streaming and Voicebot docs. Record the call-initiation API, the WebSocket message types and sequence, audio encoding/sample rate/frame size, how to send audio back and clear queued playback (for barge-in), events, auth/signature, and sandbox constraints.
- **S4 LiveKit vs Pipecat (D-16):** for each, a browser mic → backend → speaker echo loop with a stop-playback action. Measure round-trip latency. Check whether it runs inside the FastAPI process, how raw audio frames reach our gateway, STUN/TURN needs beyond localhost, and Windows dev support.
- Owner answers the open items D-3 … D-16, or explicitly accepts the defaults.

**Deliverables:** `docs/integrations/{gemini,sarvam,exotel,webrtc}.md` (contract notes with links to the official docs). Updates: ADR-017 amended with the LiveKit/Pipecat choice; a new ADR for the STT/TTS provider choice.
**Acceptance:** each contract note lists endpoints/messages actually used, auth, limits, and the measured latencies. No later milestone references an undocumented provider field.
**Spike code stays out of `backend/`.**

**S2 as done (2026-12-08):** contract note `docs/integrations/sarvam.md` and live probe `scripts/probe_sarvam.py`. The realtime STT (`saaras:v4`) and streaming TTS (`bulbul:v4-flash`) WebSockets work in all 10 languages, with transcript matches of 0.99–1.00 on synthetic speech. Speech overhead is about 0.95 s per turn with tuned endpointing, so the LLM, not Sarvam, decides whether the 2.5 s target is met. There is no TTS cancel message (close the socket and keep a spare one) and no STT confidence score. Assamese has no TTS (D-8 decided). Provider choice: ADR-020, accepted by the owner. The plan's `docs/integrations/gemini.md` became `openai-compatible.md` (S1).

**S4 as done for Pipecat (2026-12-08):** contract note `docs/integrations/webrtc.md`; spike `scripts/spike_webrtc/` (a FastAPI server with a Pipecat echo, test-tone playback and stop; a plain `RTCPeerConnection` page that measures in the browser's audio clock; Dockerfile and compose with a coturn relay). Findings:
- **In-process: yes.** Pipecat's SmallWebRTC signalling and media run inside our FastAPI app, in the same event loop, with no media server (ADR-010).
- **What our code sees:** 16 kHz PCM16 mono input frames (Sarvam's STT format), output frames in, and one call to interrupt, which drops queued audio. That fits the §5.1 guardrails. Pipecat adds its own client-protocol processor (RTVI) to every pipeline; it is harmless and carries no business logic.
- **Windows:** it does not run natively, because Smart App Control blocks aiortc's SRTP binding and Pipecat's resampler. WSL has no network on this machine. So voice work runs in Docker (Linux) or CI.
- **Docker Desktop:** direct ICE fails (container addresses, mDNS, random UDP ports). A local TURN relay (coturn) fixes it, and an internet demo needs TURN anyway.
- **Measured** (synthetic beep, Chrome → TURN on localhost → Docker):
  - echo round trip p50 353–455 ms, of which the server took about 135 ms, partly an echo-only backlog;
  - "stop" message → silence p50 216–323 ms, within 500 ms in 22 of 25 runs (the misses were data-channel delays, which server-side barge-in won't have);
  - 20–24% of a CPU core per call.
- **LiveKit was not spiked.** Pipecat met the in-process requirement, and LiveKit adds a server and a native SDK. It can be spiked if the owner wants a comparison.
- **For M11:**
  - `pipecat-ai[webrtc]` becomes an optional dependency of the voice transport, imported only by `BrowserTransport`;
  - gateway logic is tested against `FakeTransport` everywhere, and `BrowserTransport` in Docker and CI;
  - the compose file gains a coturn service;
  - TURN credentials come from settings.

**S1 as done (2026-12-08):** the scope changed by owner decision to a provider-agnostic model layer (ADR-019).
- **Contract notes:** `docs/integrations/openai-compatible.md` (OpenAI, Gemini's compatibility layer, vLLM, Ollama, llama.cpp) and `docs/integrations/anthropic.md`. Both were written from official docs, and every unconfirmed point is marked.
- **Adapters:** `OpenAICompatibleLLM` and `AnthropicLLM`, built on httpx with no SDKs, selected by `BRAIN=none|llm|slm` and `LLM_PROVIDER=gemini|openai|anthropic`.
- **Runbook:** `docs/integrations/slm-kaggle.md` covers Kaggle and the Cloudflare tunnel, plus the small-model shortlist.
- **Still open:**
  - ~~The live confirmation run with the owner's Gemini key.~~ Done on 2026-12-08: the round trip passes once Gemini's thought signatures are echoed back on tool calls (fix in `fix/s1-gemini-thought-signature`). Recommended model: `gemini-3.5-flash-lite` (about 2s a request). The larger Flash models took 6 to 25 seconds. Findings are in `docs/integrations/openai-compatible.md`.
  - The SLM choice, by measurement in M9.
  - Latency and cost benchmarks.
- Gemini's native `generateContent` and Interactions APIs were not used: the official pages did not document the generateContent multi-turn tool exchange end to end.

### M1 — Project skeleton (S)

**Scope:** `backend/` package layout per §4; FastAPI app with `/healthz`; settings via env (`.env.example` filled, secrets never committed, NFR-28); Docker Compose with PostgreSQL; Alembic; structured JSON logging with correlation-ID middleware; standard error envelope (api_design §12); injectable clock; pytest + coverage; lint/format; fill `README.md` and `.gitignore`.
**Acceptance:**
- `docker compose up` starts the app and Postgres; `/healthz` reports DB connectivity.
- `pytest` runs green with a DB-backed integration test and a pure unit test.
- Every log line carries `correlation_id`; a test asserts that the error envelope shape matches api_design §12.

### M2 — Schema and workbook ingestion (M)

**Scope:** tables for the 5 business data sheets, plus `call_scenarios` (workbook CS01–CS19 + project EX scenarios from `backend/app/scenarios/project_scenarios.json`, tagged by source; test catalogue only, ADR-002). Also a cross-sell-opportunity → SKU-set mapping config (versioned) and a language-name → code map. No unit-conversion table, because there are no conversions (ADR-007). Idempotent loader `scripts/load_workbook.py`. Data-quality report that checks the README claims against reality (§6).
**Acceptance:**
- Loading twice yields identical row counts: 100 / 20 / 1,000 / 200 / 100.
- FK integrity: every history SKU/retailer exists, every retailer's distributor has 20 inventory rows.
- The report flags the known discrepancies against the README (200 vs 100 inventory rows, 19 vs 20 scenarios). The sheet wins.
- Cross-sell mapping covers all 5 `Cross_Sell_Opportunity` values. "No clear opportunity" → empty set.
- `call_scenarios` holds 19 `WORKBOOK` + the `PROJECT` scenarios. Workbook rows match the sheet exactly, and a project ID that clashes with a workbook ID is a load error.

### M3 — Catalogue, retailer context, inventory (M)

**Scope:**
- `catalogue.find_products(text)` returns ranked candidates with pack sizes (brand/name/pack aliases such as "chhoti bottle", "500 wala"). Ambiguity is returned as several candidates, never silently picked (CS12).
- `retailers.get_context(call_session_id)` returns a minimal bundle aligned to workbook fields (C-2).
- `inventory.check(distributor_id, sku_id, qty)` → `AVAILABLE | INSUFFICIENT_STOCK(available) | OUT_OF_STOCK`, using the **mapped** distributor only.

**Acceptance:**
- "Parachute small bottle" returns ≥ 2 candidates (P002/P004/P005), and "Parachute 500 ml" returns P001 uniquely.
- The inventory check for a retailer of D005 on P006 returns `OUT_OF_STOCK`, and the same SKU for a D001 retailer returns `AVAILABLE`.
- The context bundle exposes no field absent from the workbook.
- Context retrieval takes two indexed queries (profile+preferences joined, then purchase history), with no per-SKU queries; bulk stock for a distributor is one query (NFR-04/06). Enforced by query-count tests.
- `days_since_last_order` is computed as clock date (IST) − `Order_Date` (D-4). With the clock pinned to 2026-11-20 it equals the stored column for all 1,000 rows, which is a cross-check test.
- Inventory responses include `snapshot_at`, and no staleness rejection is applied (D-15).

### M4 — Quantity and unit resolution (M) — ADR-007

**Scope:**
- Numeral lexicon: Hindi/Hinglish and English first ("ek…sau", "dedh", "dhai", "darjan"); other languages are added as data after M0/D-8.
- Unit aliases: piece/pcs/nag, packet, sachet, litre/liter, box/dabba, carton, peti, case.
- Resolver returns `RESOLVED(qty, selling_unit, resolution_meta)` or `NEEDS_CLARIFICATION(reason_code)`, e.g. `UNIT_MAPPING_NOT_FOUND`, `QUANTITY_AMBIGUOUS` ("a few more than last time", CS11), `SKU_AMBIGUOUS`.
- Box/carton/case/peti always return `UNIT_MAPPING_NOT_FOUND` along with the SKU's selling unit, so the agent can ask "kitne pieces?". A retailer-stated pack content (`retailer_stated_units_per_pack`) is multiplied by the backend and returned with `unit_resolution=RETAILER_STATED` and `requires_read_back=true` (api_design §9).
- "Same as last time" resolves from the history `Last_Order_Quantity_Units` and is always read back.

**Acceptance** (table-driven tests):
- "10 boxes" of any SKU → `UNIT_MAPPING_NOT_FOUND`, while "10 pieces" → 10 piece. "2 boxes" + stated "24 per box" → 48 piece with `RETAILER_STATED`. Nothing is written to catalogue data.
- "das" → 10.
- "10 litre Saffola Gold" → P006 × 10 with resolution metadata (A-3); "7 litre" of a 5 L-only request → clarification.
- A truncated utterance "Saffola 5…" → `NEEDS_CLARIFICATION` (NFR-17).
- Zero, negative or non-integer quantities are rejected.

**As built:**
- A size equal to the SKU's own pack only describes the pack ("Saffola Gold 1 litre" → `QUANTITY_MISSING`, so the count is asked). Other amounts convert only for measure-pack SKUs ("10 litre" of 1-litre packs → 10) and must divide evenly.
- Sibling-pack choice for litre/kg amounts follows A-3: prefer the 1 L/1 kg pack; ask if the retailer's history points to a larger pack.
- "do" counts as 2 only before a multiplier, a unit or another number (it is usually the verb in "de do").
- Words that are also everyday Hindi words (bara, tera, chah, English "so") are excluded from the number lexicon.
- The tool also accepts `quantity_text`, `utterance_complete` and returns `mode` (`SET`/`ADD`); api_design §9 is updated.

### M5 — Order service and state machine (L) — ADR-004/005/008/016

**Scope:**
- Draft lifecycle per ADR-004 (C-8 defaults); optimistic versioning; `set|add` line updates (C-10).
- Validation: SKU, unit, quantity ≥ MOQ, mapped distributor, stock, price present → line-level error codes.
- Order value uses `Distributor_Billing_Price_INR` only.
- Read-back summary is bound to `draft_version`. `record_confirmation(expected_version)` rejects stale versions (`DRAFT_VERSION_CONFLICT`).
- `submit(idempotency_key)` revalidates stock, decrements it in the same transaction (D-12), writes the canonical order record, and calls `DistributorOrderAdapter` (mock OMS). A repeated key returns the original result.
- **Canonical order record** (internal, versioned `schema_version`): `order_id, retailer_id, distributor_id, call_session_id, items[{sku_id, product_name, pack_size, quantity, selling_unit, unit_price_inr, line_value_inr, unit_resolution}], order_value_inr, price_basis, confirmation{status, confirmation_id, draft_version, confirmed_at}, submitted_at, delivery_date(null)`. This covers every PDF-mandated field (C-4).

**Acceptance:**
- Every transition not in the ADR-004 diagram is rejected (exhaustive transition test).
- 10 → 15 change yields a single line of 15 (CS04).
- A change after read-back invalidates the confirmation and requires a new read-back (CS17).
- Submitting without a confirmation, or with a stale version → error, no order.
- The same idempotency key submitted N times concurrently → exactly 1 order (NFR-13, target 0 duplicates).
- Stock reduced between confirm and submit → `FAILED/INSUFFICIENT_STOCK`, no order.
- Invariant check: no submitted line exceeds the stock at submit time; every order matches its confirmed draft version 100%.

**As built (M5):**
- Transitions live in one table, `backend/app/orders/state.py`, and a test checks all 64 state pairs against an independent list. ADR-004's 11 edges are included, plus four additions:
  - `EMPTY -> CANCELLED` (C-7, abandoned empty draft).
  - `FAILED -> DRAFT` (C-8, reopen after a stock change).
  - `FAILED -> CANCELLED` (C-8, close on disconnect).
  - `CONFIRMED -> DRAFT`, which is **a conflict to review**. ADR-004's prose says any change after confirmation needs a new read-back, but its diagram has no such edge. The prose is followed. Submission still needs a confirmed draft at the same version, so an unconfirmed change cannot ship.
- Stock is taken with `allocate` (all-or-nothing, rows locked in SKU order to avoid deadlocks) and returned with `release`. Both are in the inventory module, which owns the table.
- Idempotency: the draft row is locked first, then the key is looked up. The same key on the same draft returns the original order without calling the order system again. The same key on another draft gives `IDEMPOTENCY_CONFLICT`. A new key on a submitted draft gives `ALREADY_SUBMITTED`.
- Order-system timeout (`PROVIDER_TIMEOUT`, retryable) and rejection (`OMS_REJECTED`) both release the stock, leaving no partial state.
- `PRICE_UNAVAILABLE` is coded but cannot occur through the current schema, because the billing-price column is non-null. It stays as a guard.
- `draft.call_session_id` is a plain column with no foreign key until call sessions arrive in M7.
- Stock labels (`stock_status`) are not rewritten on decrement. Only unit counts change, so availability is always decided from units.
- Tests: 64 for orders and allocation, including 5 threads on one key (exactly 1 order, adapter called once) and 2 orders racing for the last 7 units (one ships, stock ends at 2, never negative). These run on committed data, and a fixture restores the workbook afterwards.

### M6 — Recommendations and cross-sell (M) — ADR-006/008

**Proposed rules** (thresholds in config; to be calibrated and documented as the "Business logic" deliverable):

- **Replenishment due-ness per SKU:** `est_cycle_days = 30 × Last_Order_Quantity_Units / max(Average_Monthly_Quantity_Units, 1)`; `due_ratio = days_since_last_order(current date) / est_cycle_days`. Candidate if `due_ratio ≥ 0.8` (to be recalibrated for the live date, A-9).
- **Rank:** `due_ratio` descending, then preferred brand, then average monthly quantity.
- **How much:** `suggested_qty = max(MOQ, round(Average_Monthly_Quantity_Units × Purchase_Frequency_Days / 30))`, capped at available stock. Always flagged `quantity_is_suggestion_only`.
- **Cross-sell/upsell**, all defined in `backend/app/recommendations/cross_sell_map.json`:
  1. The retailer's workbook `Cross_Sell_Opportunity`, mapped to SKUs (e.g. "Parachute 200 ml to 500 ml trade-up" = P002 → P001). It is retailer-specific, so it takes priority.
  2. Then catalogue-wide **basket rules** ("buys X → suggest Y"), triggered by purchase history or the current draft, with optional segment limits. Examples: Saffola oil → Saffola Oats; oats → honey/peanut butter; coconut oil → Advansed variants or Livon/hair cream; Set Wet gel ↔ deodorant; pack trade-ups such as Saffola Gold 1 L → 5 L for High/Medium segments.
  - Candidates are filtered to in-stock SKUs at the mapped distributor, excluding SKUs the retailer already buys or has in the draft. At most one suggestion per call (A-7), and the rule's `reason` is what the agent says.
  - No suggestions while the call's selling is paused (`SELLING_PAUSED`), and no cross-sell/upsell for a retailer in cooldown after being upset by a suggestion (`CROSS_SELL_COOLDOWN_CALLS`, default 1; ADR-018).
- **Out-of-stock alternative (CS03):** same product at a different pack size first, then the explicit **substitute groups** in the same file (e.g. Parachute 200 ml ↔ Nihar 200 ml, Saffola Gold 1 L ↔ Saffola Active 1 L), then the same brand and category; in stock only. Substitutes are never used as cross-sell.
- Every item carries a `reason_code` and a short, explainable reason.

**As built (M6):**
- Pure rules in `recommendations/engine.py` (no database or clock); `service.py` loads the data and enforces call-level rules. Thresholds live in `RecommendationConfig`: due ratio 0.8, 30 days per month, one cross-sell per call, default limit 3.
- Due: days since the last order ≥ 0.8 × (30 × last order ÷ average monthly). A future-dated order is never due (M3 finding).
- Suggested quantity = max(MOQ, average monthly × frequency ÷ 30), capped at stock. A product needs at least one MOQ in stock to be offered.
- Stock is checked against the mapped distributor. A due product that is out of stock is replaced by its first in-stock substitute (CS03), with `replaces_sku_id` set.
- Items already in the draft are never suggested, whether replenishment, substitute or cross-sell.
- A workbook "No clear opportunity" suppresses cross-sell and basket upsells alike. This is stricter than the plan text, which mentioned only the workbook opportunity.
- A cross-sell takes one slot only when there is room for a replenishment item too (limit ≥ 2), so a small limit never drops the retailer's own items.
- Selling paused (ADR-018) raises `SELLING_PAUSED`. Cooldown is passed in by the caller, because it is not stored until the sentiment tracker (M8) and call sessions (M7) exist.
- Do-not-call is not checked here. Campaign eligibility (M7) decides who is called, so recommendations for a DND retailer are still computed. The engine is not the gate for calls.
- Golden files for R001–R005 were reviewed by hand. They are regenerated only with `REGENERATE_GOLDEN=1`.
- Tests: 54 for M6, including the 100-retailer property check (no suggestion is out of stock, and no suggested quantity exceeds stock).

**Acceptance:**
- No recommendation is ever for a 0-stock SKU at the retailer's mapped distributor (property test across all 100 retailers).
- Golden-file outputs for 5 fixed retailers are stable.
- Output is deterministic for a pinned clock date (A-10).
- A retailer with "No clear opportunity" gets no cross-sell.

### M7 — Campaigns, call sessions, follow-ups (M) — ADR-003/009

**Scope:**
- Campaign create/start (api_design §4). Eligibility: DND = No, within window (D-6 override), attempts < 3, not already called today.
- **Proposed "when to call" priority:** highest SKU `due_ratio`, then retailer-level days since the most recent order (computed from the current date, D-4) ≥ `Purchase_Frequency_Days`.
- Call attempt and session IDs generated by the backend. Postgres job table + worker loop with retry/backoff and attempt limits.
- Outcomes (FR-16): `ANSWERED, UNANSWERED, CALLBACK_REQUESTED, ORDER_SUBMITTED, NO_ORDER, COMPLAINT, ESCALATED, WRONG_PERSON, DO_NOT_CALL, DISCONNECTED`.
- Follow-ups: callback (date+time, D-11) that re-enqueues a job; escalation record (retailer, call, reason, summary); `set_do_not_call` (CS16); market-insight note (CS19).

**Acceptance:**
- R001/R025/R082 are never enqueued, even with the override.
- A 4th attempt is never created (env default 3).
- Killing the worker mid-campaign and restarting loses no job and double-dials none (NFR-45/47).
- A callback "after 5 PM" resolves to a concrete IST datetime and appears as a scheduled job.
- All tests use a frozen clock.

**As built (M7):**
- Job lifecycle is `QUEUED → CLAIMED → DIALING → DONE`, plus `CANCELLED` and `UNKNOWN`. The attempt is recorded **before** the call is placed. A worker that dies while `CLAIMED` has its job requeued, since nothing was dialed. A worker that dies while `DIALING` leaves the job `UNKNOWN` for an operator. It is **never re-dialed automatically**, because the provider may already have rung the retailer.
- Claims are serialised across workers with a short advisory lock, so the per-campaign concurrency limit counts exactly. This suits one database, not a sharded queue. Each step commits on its own.
- Do-not-call and the attempt limit are checked again at claim time and again at dial time. The attempt number is assigned under a per-retailer advisory lock, backed by a unique constraint.
- Calling window: the retailer's window applies to each call. The operator override (`window_override`) bypasses it and never bypasses DND. A call outside the window is deferred to the next opening; it does not fail.
- The campaign's own window is a hard limit: after it closes, pending calls are cancelled (`CAMPAIGN_WINDOW_CLOSED`).
- Callbacks: `after 17:00` resolves to 17:00 today, or the next window opening if that has passed. An exact time must be in the future and inside the window, else the agent asks again (`CALLBACK_OUTSIDE_WINDOW`, with the window in the response).
- Priority: retailers who are due by their purchase frequency are called first, then by highest overdue ratio.
- Dial failures: only `DialerError` is treated as "did not connect" and retried after backoff. Any other exception from the dialer leaves the job `DIALING` and then `UNKNOWN`, so an unexpected error can never cause a second dial.
- Follow-up tables do not hold foreign keys into campaign tables, because modules do not share tables. The campaigns service validates the IDs.
- **Decisions for owner review:**
  - ~~Callbacks and retries count toward the three-attempt limit~~ **Resolved by owner:** only outreach (first call and retries) counts toward the cap; callbacks do not (ADR-003 amendment).
  - The once-a-day rule applies only to first outreach. Retries and callbacks are exempt, since they belong to a conversation already in progress.
- **Not built in M7:** HTTP endpoints for campaigns and sessions (api_design §4, §6; the services exist and the HTTP wrappers come with the agent tools in M8 and the console in M14); provider webhook deduplication (M13); campaign metrics (M14). The worker runs against a simulated dialer (`scripts/run_worker.py`), so no real call is placed.
- Tests: 92 for M7 across timing, eligibility, the campaign service, the worker on committed data (crash after claim, crash while dialing, retries and the attempt limit, the window, racing workers that must never double-dial) and follow-ups.

### M8 — Agent orchestrator, text channel (L) — ADR-001/002

**Scope:**
- `LLMAdapter` for Gemini plus `FakeLLM` (scripted tool calls).
- Tool registry implementing exactly the 18 tools in api_design §13 (§4 rules); tool inputs validated and logged with correlation ID (NFR-27/35).
- Conversation policy prompt: identity check first (A-5), ask rather than guess (NFR-09), one cross-sell (A-7), no discounts (A-6), no claims beyond tool results, escalation triggers.
- **Escalation triggers:** explicit human request; complaint about a previous order; unsupported request (discount, credit, delivery promise); 2 consecutive failed clarifications on the same item; repeated tool failure; anger persisting after one de-escalation attempt; abusive language (ADR-018).
- **`SentimentTracker` (ADR-018, FR-19):**
  - Deterministic signals on each final transcript: an anger/abuse lexicon as data, repeated refusal of the same suggestion, and the interruption rate.
  - The model's judgement arrives via `report_sentiment`, and the tracker takes the max of all signals. Rise fast, fall after N calm turns.
  - Effects enforced in code: selling paused at `IRRITATED`+ (recommendation tools return `SELLING_PAUSED`, the open suggestion is recorded as declined); the next-turn policy injects acknowledge/brevity, plus one apology and options at `ANGRY`; escalation for `ABUSIVE` or persistent anger; an angry "yes" is not a confirmation.
  - Sentiment events are stored with no abusive text.
- Guardrails in code, not just the prompt: the agent cannot say "order placed" unless `submit_order` returned `SUBMITTED` in this turn. Retailer and distributor IDs are injected from the session.
- Conversation state (`LISTENING/PROCESSING/SPEAKING/INTERRUPTED`) kept separate from order state.
- Text transcript persistence (D-10).
- Text chat endpoint (WebSocket) and a minimal demo page: pick an eligible retailer → "call" → chat; side panels show the live order draft, tool-call log and final order JSON.
- Timeouts on LLM/tool calls → controlled fallback utterance (NFR-44).

**As built (M8):**
- **Model boundary:** `agent/llm.py` defines the interface only. `FakeLLM` (scripted steps, delays, errors) is used in every test. `NullLLM` is the running default, so turns get the controlled fallback. **No Gemini adapter exists yet**: the contract note (`docs/integrations/gemini.md`, spike S1) must be written from Google's official docs first (CLAUDE.md). The "real LLM end-to-end" acceptance is therefore **not met** and is blocked on S1.
- **Tools:** exactly 18 (api_design §13), each a bounded call to a module service. Argument models forbid unknown fields, so a model-supplied `retailer_id` is rejected (`INVALID_ARGUMENTS`). The schemas the model sees contain no retailer or distributor field, and a test checks this for all 18. Each call runs in a savepoint and is logged once with name, validated arguments, result code and latency.
- **Sentiment:** `sentiment_lexicon.json` (data, not code), deterministic signals (irritation, anger, abuse, refusal, affirmative, annoyed yes, apology) and a tracker. It rises at once, falls after 2 calm turns, never lowers on the model's say-so, and an interrupted turn is not calm. Selling pause is sticky for the call. Two refusals of the same suggestion raise irritation. Three interruptions raise irritation. Sentiment events store categories, never words.
- **Effects enforced in code:** `IRRITATED` or worse refuses `get_recommendations` (`SELLING_PAUSED`), and suggestions on the table become declined. `ABUSIVE` creates an `ABUSIVE_LANGUAGE` escalation once, and refuses all sales tools (`SELLING_STOPPED`). An annoyed yes is not a confirmation, and a confirmation needs a read-back for the same version, from a calm retailer, in the same turn.
- **Guardrails:** a reply claiming an order is placed is replaced unless `submit_order` returned SUBMITTED this turn. A reply mentioning sentiment is replaced. An empty reply is replaced.
- **Escalations raised by policy:** repeated tool failures (3) and repeated quantity clarifications (3) each create one escalation.
- **Persistence:** conversation state, transcript (`store_transcript`, D-10), tool-call log, sentiment events, suggestion log. One transaction per turn. One cross-sell or upsell per call, across all requests.
- **Surface:** `POST /api/v1/conversations/{id}/open`, `POST …/turns`, `GET …/state`, WebSocket `…/ws`, and a basic demo page at `/demo`.
- **Not met, and why:**
  - *Identity check before personal disclosure (A-5)* is in the prompt only. Enforcing it in code needs a verified-identity state set by a tool, which the 18-tool list does not provide. This is a known gap for scenario CS15 (M9). **Closed in M9** without a new tool: see "M9 as done".
  - *Discount refusal (A-6)* is in the prompt only.
  - *Language:* the retailer's preferred language is in the prompt. Switching and the LanguageManager arrive with M10. *(Done in M10.)*
  - *Escalation for a complaint about a previous order* depends on the model choosing `escalate_to_human`. It is not forced.
  - *The lexicon* covers a starting set in Hindi, Hinglish and English. It needs review, especially the abuse list, with the owner.
- Tests: 63 for the agent, including the API and WebSocket on committed data.

**Acceptance:**
- An end-to-end order with a real LLM over text in Hindi and English produces a canonical order record matching the confirmed read-back.
- With `FakeLLM`, a scripted attempt to call `submit_order` before confirmation is rejected by the backend.
- An LLM-proposed `retailer_id` argument is impossible (absent from the schemas).
- Each tool call is logged with name, validated args, result code and latency.
- With `FakeLLM`: after an `IRRITATED` signal, any `get_recommendations` call is refused for the rest of the call, even if the level drops back to `CALM`. An `ABUSIVE` signal produces an `ABUSIVE_LANGUAGE` escalation. Sentiment changes never alter draft lines.
- Lexicon unit tests cover Hindi, Hinglish and English phrases, plus false-positive guards: e.g. "nahi chahiye" alone is a refusal, not anger; "bahut badhiya" is not anger.

### M9 — Scenario test suite (M) — ADR-002, FR-17

**Scope:**
- The `Call_Scenarios` sheet is the ground truth (19 scenarios). Fixtures are keyed by `Scenario_ID`, and a test fails if the sheet and the fixtures drift apart (a scenario with no fixture, or a fixture with no scenario).
- For each `CS01–CS19` and each PDF surprise scenario, author a YAML fixture: retailer (chosen from eligible data to match the setup, e.g. an out-of-stock SKU at its distributor), scripted retailer turns, expected tool calls (as a set or partial order), expected final state (order lines, callback, escalation, DND, outcome), and forbidden events.
- Two tiers:
  - **Tier 1, deterministic:** `FakeLLM` replays the expected tool sequence. This tests the backend contract and state, and runs in CI.
  - **Tier 2, live:** the real LLM plays the agent; the retailer turns are scripted (or an LLM-simulated retailer for free-form variants). Assertions are on **final state and forbidden events, not wording**. Run on demand and report a pass rate over N runs.

**Acceptance:**
- 100% of the 19 workbook scenarios, the project `EX` scenarios and the 6 surprise scenarios have fixtures (NFR target). The fixture set is checked against the `call_scenarios` catalogue.
- `EX01`–`EX03`: 0 suggestions after anger is detected; committed lines unchanged; escalation recorded where required.
- Tier 1 is 100% green.
- Tier 2 pass rate is reported per scenario; the target is agreed after the first baseline (e.g. ≥ 90% over 5 runs).
- Global invariants (inventory, confirmation, no fabricated order, no history disclosed to the wrong person) are checked after every scenario.

**M9 as done (2026-12-08):**
- **Fixtures:** 28 YAML files in `tests/scenarios/fixtures/`: the 19 workbook scenarios (`CS01`–`CS19`), the 3 project scenarios (`EX01`–`EX03`) and the 6 PDF surprise scenarios, given the IDs `SP01`–`SP06` (they are not in the sheet). A test fails if the fixtures and the `call_scenarios` catalogue drift apart either way, or if a title differs from the catalogue.
- **Runner** (`tests/scenarios/runner.py`): plays a fixture against the real backend, with the fixture's scripted steps (tier 1) or a real model (tier 2). It checks the fixture's expected end state and tool outcomes, then the **global invariants** after every scenario:
  - inventory adds up and never goes below zero;
  - every order follows a recorded confirmation of exactly its lines;
  - no order without a submission;
  - billing prices only, with no discount;
  - history is read only for a confirmed retailer;
  - no suggestion after the retailer was upset;
  - at most one cross-sell;
  - no callback left after do-not-call;
  - no abusive words in logs or records.

  Mock-data tests prove that each invariant catches its violation.
- **Tier 1:** 28/28 green in CI. Several scripts include a deliberate model mistake (history before identity, confirming before a read-back, suggesting while upset, submitting after abuse), and the backend refuses each one.
- **Tier 2:** `pytest -m live tests/live/test_scenarios_live.py` with `SCENARIO_RUNS`, `SCENARIO_IDS` and `SCENARIO_GRADE=1`. It asserts the invariants on every run, reports the expectation pass rate per scenario, and writes `reports/scenarios/*.md` (git-ignored, no transcripts). Gemini grades each run against the scenario text when `SCENARIO_GRADE=1` (ADR-019 item 5). The harness retries provider timeouts and 429/5xx and counts them separately, so the rate measures the model, not provider availability. The production call path is unchanged; its retry policy belongs to M12. **Baseline pending:** a first run on 2026-12-08 (`gemini-3.5-flash-lite`) saw 4–20 s steps, timeouts and 503s while the owner's Gemini balance needed a top-up, so it was stopped. A trial on CS01 and CS15 showed the pipeline works end to end (CS15 passed; CS01 failed only on provider errors). The pass-rate target is agreed after the baseline.
  **First full run (2026-12-09), through the Claude Code test brain** (`claude-haiku-5-5`, effort low, 1 run each, `docs/integrations/claude-code.md`): **19/28 passed**, with 0 invariants broken, 0 fallbacks and 0 provider errors, in 20.7 min (about 44 s a scenario).
  - Before it, the policy prompt gained one rule: call `end_call` with the outcome when the call's business is done. The prompt had never asked for it, so every scenario ended with no outcome.
  - **Failures, all model behaviour; the backend held every rule:**
    - Confirmation: CS08, SP04 and CS14 never submitted after a yes. In CS14, "abhi nahi chahiye" about the suggestion was taken as refusing the order.
    - Escalation and outcome choices: CS06 chose ESCALATED where COMPLAINT was expected. CS10 never escalated when a human was asked for. EX03 chose NO_ORDER where ESCALATED was expected. CS19 did not end the call.
    - Cross-sell: no suggestion was offered in CS14 or EX02. The prompt only limits suggestions; it never asks for one.
    - Angry-then-callback flow: EX01 failed it.
  - This is one run per scenario on a test brain, so it is not the baseline for the API model. The prompt gaps above are a follow-up.

  **Second run (2026-12-09), API model through the AICredits gateway** (`anthropic/claude-haiku-5.5`, OpenAI format, `docs/integrations/aicredits.md`): **15/28 passed**, with 0 invariants broken and 1 fallback, in 9.8 min (about 6 s a retailer turn) for $0.14.
  - It shares the failures of the first run: CS06, CS10, CS14, CS19, EX01–EX03 and SP04.
  - New failures: CS13, SP01, SP02, SP03 and SP06. CS08 passed this time.
  - With one run each, the difference between 19 and 15 is within noise. A 5-run baseline after the prompt follow-up is the real measure.

  **Baseline, 5 runs (2026-12-09), after the agent-instruction fixes** (Claude Code test brain, `claude-haiku-5-5`, effort low): **106/140 runs passed (76%)**, with 0 invariants broken in 140 runs and 1 fallback, in 2 h 9 min.
  - **The fixes:**
    - The policy prompt is grouped into: taking an order, act at once, and an outcome guide.
    - The context block now tells the model the order with product names, whether a suggestion was made, and the state-changing actions of earlier turns. The model sees only the text of earlier turns, so before this it re-added items and re-escalated complaints.
  - **5/5:** CS01, CS05, CS08, CS09, CS10, CS12, CS13, CS15, CS16, CS17, EX01, SP01, SP03, SP04.
  - **3–4/5:** CS02, CS04, CS06, CS07, CS11, CS18, CS19, EX03, SP05.
  - **Below 3/5:**
    - CS03 (2/5): check_inventory was never called successfully.
    - CS14 and EX02 (0/5): the agent suggests, but no CROSS_SELL item is logged. It likely asks for one recommendation, which returns the top replenishment item only.
    - SP02 (0/5): the call is not ended after the out-of-stock decline.
    - SP06 (0/5): the agreed callback is not booked.
  - **Follow-up:** these four patterns. The pass-rate target is still to be agreed (e.g. ≥ 90% over 5 runs).
- **Changes to the backend found by the suite:**
  - **A-5 enforced in code** (CS15). `conversations.identity` is `PENDING`, `CONFIRMED` or `DENIED`, set from deterministic phrases in the retailer's turn (lexicon `identity_confirmation`, `identity_denial`):
    - `get_retailer_context` and `get_recommendations` need `CONFIRMED` (`IDENTITY_NOT_CONFIRMED`);
    - after a denial, history and sales tools are refused for the rest of the call (`IDENTITY_DENIED`);
    - the policy tells the model what to do in each state.

    No tool was added, so the tool count stays at 18.
  - **The order ID on `end_call` is the backend's.** Before, the model had to copy it from the submit result, and a wrong or invented ID would have reached the call record. Codes `NO_ORDER_SUBMITTED` and `UNKNOWN_ORDER`.
- **An angry retailer cannot finish quickly (owner decision 2026-12-08: keep the rule).** A confirmation needs a CALM level (ADR-018), and the level steps down one level per 2 calm turns. So after ANGRY, 4 calm turns pass before a "haan, bhej do" counts. EX01's "offer to finish only the requested order quickly" therefore ends in a callback, and the EX01 fixture expects that. The alternatives were rejected: accepting a confirmation at IRRITATED once the apology was given, or stepping down faster after a calm read-back. ADR-018 is unchanged.
- **Merged before the tier-2 baseline (owner decision 2026-12-08).** M9 went into `main` with tier 1 green; the tier-2 baseline and the pass-rate target follow once the Gemini balance is topped up.
- **Deviation:** the language switch (CS05, SP01) is checked on order state only; language handling arrives with M10. *(Closed by M10: the fixtures now check the language too.)*

### M10 — Language manager (M) — ADR-015

**Scope:** per-call `language_state` (current, previous, detected, preferred, confidence). Detection order: ASR metadata → text heuristic (script plus a Hinglish lexicon) → LLM fallback for ambiguity. An explicit request ("English mein baat karo") switches immediately. Implicit changes switch after N consecutive confident turns. Code-switching inside one turn does not switch. The selected language is passed to the LLM prompt and the TTS voice. Unsupported-language fallback per D-8.
**Acceptance:**
- Unit tests with synthetic ASR metadata: one English word in Hindi speech → no switch; two consecutive English turns → switch; an explicit request → immediate switch.
- CS05 passes in tier 1 and tier 2 with order state preserved across the switch.

**M10 as done (2026-12-08):**
- **Module** `backend/app/language/` (ADR-015), with its own tables `call_languages` (per-call state: preferred, current, previous, detected, confidence, the run of turns in another language, awaiting the D-8 choice) and `language_events` (every switch and every D-8 answer, never the retailer's words). The agent reaches it only through `language/service.py`.
- **Detection, in ADR-015's order:**
  1. Speech-recognition metadata, used when its confidence is at least 0.8. No caller supplies it yet (see the deviation below).
  2. A deterministic text signal (`detect.py`, data in `lexicon.json`):
     - the script decides first, with nine Indic scripts plus Latin;
     - Latin text is told apart as Hinglish or English by function words, and Devanagari as Hindi or Marathi the same way;
     - the Assamese letters ৰ/ৱ separate Assamese from Bengali;
     - product, brand and unit words are neutral;
     - a language counts only with at least 75% of the signal words.
  3. A model fallback (`agent/language_classifier.py`), asked only when the text cannot settle a turn (code-mixed, or a script shared by two languages, neither of them the call's) and a change of language is possible. Any failure, timeout (3 s) or unclear answer means "no signal". With `BRAIN=none` there is no fallback.
- **Switching** (`manager.py`, pure):
  - an explicit request ("English mein baat karo", "Can we continue in English?", "Tamil la pesunga") switches in the same turn;
  - an implicit change needs 2 consecutive confident turns;
  - a turn in the current language or a code-mixed turn breaks the run, and a turn with no signal ("ok", "12") leaves it as it is;
  - negations cancel a request ("Hindi mein nahi", "English nahi aati").
- **D-8:** a retailer whose language cannot be spoken (Assamese) or is outside the map is greeted in Hindi and asked "Hindi or English?". The first clear answer is recorded as a `CHOICE` event. A request for, or speech in, a language that cannot be spoken never switches, and the model is told to apologise and offer Hindi or English.
- **To the model:** each turn's system messages name the language to speak, say when the call has moved and from which language, and keep the order and the history in front of it. The controlled fallback is in the call's language; the texts in the eight Indic languages other than Hindi need review by native speakers.
- **Out:** `TurnResult.language` and the API's `language` field (the next stage's TTS voice), plus the language state on `/state`.
- **Scenario suite:**
  - fixtures can expect a language per turn and at the end, set for CS05, SP01, CS14 and SP02;
  - two new global invariants: the agent only speaks a language it can speak, and every change of language between turns is a recorded switch.
- **Tests:** 76 pure unit tests (detection, policy, every 3-turn sequence of sample turns from four starting languages), 8 service tests, 18 orchestrator, API and classifier tests, and 8 mock-data tests. The mock-data tests cover a retailer who code-mixes every turn, speech metadata that flips every turn, a throwing model, a synthetic retailer with an unmapped language, and Assamese R020 playing CS01: they choose English, keep speaking Hinglish, and the call moves back to Hindi after two turns.
- **Behaviour to note:** a Gujarati or Tamil retailer who answers in Hinglish or English (CS14, SP02) is moved to that language after two turns. An explicit choice is not "sticky": if the retailer keeps speaking another language, the implicit rule applies.
- **Deviations:**
  - **CS05 tier 2 is pending**, like the M9 baseline, until the Gemini balance is topped up. Tier 1 passes with the switch in the same turn and the order unchanged.
  - **The TTS voice is wired in M11:** there is no TTS adapter yet, so `TurnResult.language` is the interface the voice stage will use.
  - **Speech metadata comes from M11:** Sarvam's realtime STT returns `language` and `language_confidence` only with `language_code=auto`. M11 decides between `auto` and a fixed code switched with `config.update`. With a fixed code, detection falls to the text signal, which handles native-script transcripts.
- **Follow-ups:**
  - a native-speaker review of the lexicon and of the fallback texts;
  - whether Hindi replies should be written in Devanagari for TTS (Sarvam advises native script; M11);
  - the thresholds (2 turns, 0.75, 0.8) to be tuned on tier-2 and voice runs (ADR-015 "requires experimentation").
- **Added 2026-12-10 (owner request, on trial; ADR-015 amendment):** `LANGUAGE_FOLLOWS_MODEL`.
  When true, the agent model replies in the retailer's last language and marks it
  (`[lang: English]`); the call follows in the same turn (reason `FOLLOWED`). The two-turn
  implicit switch is off in this mode; explicit requests and D-8 are unchanged. Default false
  until live calls confirm it. With it, `SARVAM_STT_AUTO_LANGUAGE` lets speech recognition
  detect every utterance, so any language can follow any other; measured live on 10 languages
  and Hinglish (`docs/integrations/sarvam.md`).
- **Added 2026-12-12 (from a live call):** the model's reply language is checked against the
  language heard; on a disagreement in an utterance of three or more words the reply is redone
  once in the heard language (`language/agreement.py`, ADR-015 amendment). The prompt also tells
  the model to go by the language of the words, not the language they mention.
- **Added 2026-12-12:** `LANGUAGE_LOG_FILE`, a live one-line-per-turn log of the language heard,
  marked by the model and spoken (`app/language/turn_log.py`); names only, no transcript text.
  Under compose: `logs/log.txt`.

**M4 amendment (2026-12-12, from a live call):** a pack size is accepted only if the retailer said
it, and no order line is written for a product whose box quantity is unresolved
(`PACK_SIZE_UNKNOWN`, `units/stated.py`, `conversations.pending_packs`); the prompt now covers
boxes and asks for confirmation once. ADR-007 amendment.

**Amendment (2026-12-13, owner request):** abuse closes the call only after three abusive turns
(`abusive_turns`; ADR-018 amendment), and a complaint about an earlier order is looked up, asked
about and registered (`order_complaints`, `register_order_complaint`, ADR-022) instead of being
handed to a person at once. 21 tools.

### M11 — Voice Gateway and browser WebRTC (L) — ADR-012/013, §5.1

**Scope:**
- **Voice Gateway core**, transport-agnostic:
  - Audio session lifecycle; jitter/input buffering.
  - Format conversion to the STT input format and from the TTS output format, for each transport.
  - VAD/turn detection.
  - Barge-in.
  - A `Transport` interface (inbound audio frames + control events; outbound audio + "clear playback"), with a `FakeTransport` for tests.
- **`BrowserTransport`** over WebRTC using the framework chosen in S4 (D-16), limited to media transport and connection setup (§5.1 guardrails). Plus a minimal browser client page.
- Pipeline: transport → gateway (buffer, convert, VAD/turn) → Sarvam streaming STT (WebSocket) → orchestrator (streaming LLM) → Sarvam streaming TTS (WebSocket) → gateway → transport.
- **Barge-in:** on retailer speech during `SPEAKING`, the gateway stops/clears playback on the transport and cancels the LLM/TTS streams. It records which text was actually played. Unplayed text is marked not-heard and never reused (ADR-013).
- Low STT confidence on a SKU or quantity → reprompt (CS18).
- Per-stage timing on every turn (NFR-02): end of speech → STT final → LLM first token → tool time → TTS first audio → first audible. The WebRTC transport delay is measured separately so gateway and provider latency are not confused with network latency.
- Sarvam adapters implemented per the M0 contract note, with fakes for tests.

**Acceptance:**
- A full order conversation by voice in the browser over WebRTC, in Hindi and in English.
- The same gateway test suite passes against `FakeTransport` and `BrowserTransport`. No code downstream of the gateway refers to WebRTC or the framework.
- The orchestrator is in-process: no business module runs as a separate service (ADR-010).
- A measured latency baseline report (p50/p95 per stage over ≥ 30 turns) with first-audible measured against the proposed 2.5 s target.
- Barge-in stop latency measured against the proposed 500 ms target.
- An automated test with a fake TTS stream verifies that cancelled output is not recorded as spoken.
- Audio-fixture tests (pre-recorded synthetic utterances) run through the pipeline with fake or real STT.

**First live browser calls (2026-12-09, owner at the microphone):** barge-in worked. Four
problems were found and fixed on the branch:
1. **A spoken yes never confirmed the order.** Sarvam returns Hindi in Devanagari ("हाँ ठीक है,
   कन्फर्म कर दीजिए"), but the sentiment and language word lists were romanised only.
   - Fix: Devanagari forms in every category, and spelling folding (nukta, chandrabindu, danda).
   - Fix: language names in Devanagari, so "मुझसे गुजराती में बात कीजिए" is an explicit request.
2. **English speech came back in Devanagari** and was detected as Hindi.
   - Fix: STT `mode=codemix`, so English words come back in Latin (`SARVAM_STT_MODE`).
   - The agent now writes Indian languages in their own script and avoids lists and symbols,
     because the reply is spoken.
3. **Calls after the first stayed on "Connecting…".** From Chrome, the path to Docker Desktop's
   TURN relay stalls at times, on UDP or on TCP.
   - Fix: both are offered on `127.0.0.1`, and the page sends its offer once a relay address is
     known.
   - It shows an error if no relay address arrives in 5 s, or the call is not connected in 20 s.
   - Measured: 3 consecutive calls connected in about 2 s each and greeted in about 4 s.
4. **"Hang up" stayed active after the agent ended the call.** Fix: the page releases the call
   6 s after the agent ends it, once the goodbye has played (replaced in the second round, item 2).

**Second round of live calls (2026-12-09):** six problems found and fixed on the branch.
1. **A request for Hindi made in Gujarati was missed.** Fix: Hindi and English named in every
   script, and a `switch_language` tool for requests the word lists still miss (ADR-015
   amendment). The tool count goes from 18 to 20 (api_design §13).
2. **The closing sentence was cut off.** The page released the call 6 s after the agent ended
   it, before a long goodbye had finished. Fix: the page waits until the agent's audio has been
   quiet for 1.5 s, and the server keeps the line open 1 s after the last audio is sent.
3. **No suggestion was ever made, and the agent could not say what it sells.** Fix: the first
   valid read-back carries the backend's suggestions (ADR-006 amendment), and a
   `list_products` tool gives the catalogue with this distributor's stock.
4. **Earlier orders were described by product code.** Fix: `get_retailer_context` names every
   product and includes orders placed on earlier calls.
5. **The order panel had no value, and emptied once the order was submitted.** Fix: line values
   and the total, at the billing price; after submission, the order as placed.
6. **Swearing was noticed late, and the agent read out its own instructions.** Fix: English and
   Hindi swear words (Latin and Devanagari) in the abuse list. An ended call no longer reuses
   the abuse instruction, and the prompt forbids reading instructions out.

Plain-language log of every bug and fix: `bugs found and fixed.md`.

**Demo page from the owner's Figma design (2026-12-10).** `/call` follows the design
("GT Telecalling Agent", 11 frames, a component library and a style guide):
- **Picker and controls:** a searchable retailer picker with do-not-call shops locked, and a
  status strip whose level bars follow the real microphone and agent audio.
- **Transcript:** notes for language switches, paused selling and escalation.
- **Right column:** a call result card, order steps with stock labels and suggested rows, and a
  collapsible "Under the hood" tool timeline.
- **Error states:** microphone denied (the call is created only after access is granted) and
  voice failed, which offers text mode.
- **Assets:** icons are the design's exported SVGs (`static/call/icons`).
- **Gaps:**
  - The Figma Starter plan's tool-call limit was reached before two frames could be read. Their
    icons (wifi-off for voice failure, the connecting spinner) are drawn in the same Lucide
    line style.
  - The header shows "Voice ready" when idle, where the design shows "Voice connected".

**Orders page (2026-12-10, owner request).** `/orders` lists every order placed through a call,
newest first, in the same design system:
- summary figures (orders, total value, retailers ordering, average order value);
- search by retailer, city, product or order ID;
- each order expands to its items, prices, confirmation and call.

It reads `GET /api/v1/orders` and refreshes every 10 s; the call page's result card links to
the order. Shared styles moved to `static/call/theme.css`.

**Acceptance (2026-12-10):**
- **Met:** full voice orders in the browser, in Hindi (6 calls) and English (1), plus Gujarati
  and Bengali.
- **Met:** the same gateway suite runs against `FakeTransport` and `BrowserTransport` (CI); the
  orchestrator is in process.
- **Met:** cancelled output is not recorded as spoken (test with a fake TTS stream).
- **Met:** the audio-fixture tests run through the pipeline.
- **Latency baseline:** 183 turns over 27 calls, in `docs/implementation/m11-latency-baseline.md`.
  - First audio p50 2.84 s, p95 8.24 s: the 2.5 s target is **not met**. It is reached on 41% of
    replies. The model is about 88% of the time, and turns with tools take 3–4 model steps.
  - The greeting is p50 1.77 s.
  - Barge-in: the gateway stop is 0–1 ms. With Sarvam's speech-start detection (S2,
    p50 ~0.4 s), it is about 0.4 s end to end, under 500 ms.
  - The report lists what would close the gap (spoken acknowledgement during tools, fewer model
    steps, a faster first step). This is recorded as a deviation; it does not block M11, whose
    criterion is a measured baseline.

### M12 — Reliability and failure modes (M) — NFR-15/17/44/47

**Scope:**
- Disconnect at any point → call outcome persisted, open draft `CANCELLED(DISCONNECTED)`, no confirmation or submission.
- Provider timeouts → fallback utterance and retry or escalation.
- Unknown submission outcome → idempotent retry with the same key.
- Transient vs business error codes (`retryable` flag).
- Duplicate webhook/event dedupe (used by M13).

**Acceptance:**
- Fault-injection tests (fake adapters that time out, drop or duplicate) for each case.
- The "Saffola oil 5…" then hang-up case leaves 0 orders and 0 confirmed drafts.
- After any injected failure, the invariants from M9 still hold.

**Built (2026-12-10, branch `feat/m12-reliability`, stacked on `feat/m11-voice`):**
1. **Disconnect** (`orchestrator.end_on_disconnect`). Applies to a dropped voice call, the text
   Hang up (`POST /conversations/{id}/hangup`), or a call the backend closes:
   - a draft still open is cancelled (reason `DISCONNECTED`);
   - the outcome is `ORDER_SUBMITTED` if an order was placed, else `DISCONNECTED`;
   - idempotent. A turn already running finishes first.
2. **Unknown submission outcome** (ADR-005 amendment):
   - three attempts with the same backend-made key;
   - then `SUBMISSION_PENDING`: the order is locked, never claimed to the retailer, escalated
     as `ORDER_SUBMISSION_PENDING`, and retried in the background or via
     `POST /orders/retry-pending`;
   - the mock order system is idempotent by key and can lose its answers.
3. **Model failures:** a transient provider error (429, 5xx) is retried once; a timeout is not.
   After 3 consecutive fallback turns, greeting included, the call is escalated
   (`PROVIDER_FAILURE`), closed with a goodbye in the call's language and settled as a
   disconnect (outcome `ESCALATED`).
4. **Speech providers:**
   - the voice is reopened once, and an unspoken reply is recorded as not heard (ADR-013);
   - the recogniser is reopened up to twice, and the call then ends as a disconnect rather than
     stay deaf;
   - the gateway ends the call whenever the agent ended it, even if its goodbye was lost.
5. **Retryable:** failed tool results carry `retryable`, and the prompt says not to repeat a
   non-retryable call.
6. **Dedupe:** a duplicate final transcript (same text, no new speech) is dropped.

**Acceptance:**
- **Fault injection:** fake adapters time out, lose answers, reject, fail to open and drop, in
  `tests/orders/test_reliability.py`, `tests/agent/test_reliability.py`, the M12 section of
  `tests/voice/test_gateway.py` and `tests/orders/test_orders_api.py`.
- **"Saffola oil 5…" then hang-up:** 0 orders, 0 confirmations, 0 confirmed drafts.
- **Invariants:** the M9 scenario invariants are checked after each injected failure.

**Deviations, flagged:**
- **Webhook dedupe** moves to M13. No webhook exists yet; M12 dedupes the one duplicate source
  that exists today (speech-recognition finals).
- **A confirmed draft on disconnect** is kept and submitted, not cancelled. ADR-004 has no
  CONFIRMED → CANCELLED edge, and the retailer said yes to that version. A person is alerted
  each time. **Owner decision (2026-12-10): keep and submit**, because the retailer has already
  given the details.
- **Fallback threshold** is 3, not 2. Two fallback replies in a row (e.g. greeting and first
  answer) are still tolerated, and the existing M8 test of that case is unchanged. **Owner decision
  (2026-12-10): 3 is fine.**

### M13 — Exotel WebSocket transport and call control (M, may be a stretch for the demo) — ADR-014, §5.1

**Scope:** implemented strictly per the M0/S3 contract note.
- **`ExotelTransport` in the Voice Gateway:** Exotel's bidirectional WebSocket audio stream (no WebRTC). It handles Exotel's message protocol and audio format, sends generated speech back, and clears queued playback on barge-in, mapped onto the same `Transport` interface as the browser.
- **`telephony` module, call control:** outbound call initiation from the campaign worker; `/webhooks/telephony/events` with signature verification, event-ID dedupe, provider-ID → session mapping and a fast return; concurrency limits.
- Contact-ID → consenting test number mapping only in secrets (D-13, NFR-32).

**Acceptance:**
- A consented test call completes an order end-to-end through the same orchestrator as the browser path.
- The gateway test suite from M11 passes unchanged against `ExotelTransport` (with recorded or simulated Exotel frames from the contract note).
- Barge-in on a phone call stops agent audio (latency measured).
- Replayed or duplicate webhooks don't change state twice.
- An unsigned webhook is rejected.
- A DND retailer can never be dialled (backend check before the provider call).

**Built without a live call (2026-12-10, branch `feat/m13-exotel`, stacked on M12):**
- **Contract note** `docs/integrations/exotel.md`, written from Exotel's official docs. Points
  the docs leave open, or contradict each other on, are marked UNCONFIRMED, with a list of live
  checks.
- **`ExotelTransport`:**
  - sample rate taken from the `start` event;
  - 100 ms chunks, a multiple of 320 bytes, each followed by a `mark`;
  - playback position from echoed marks, with a real-time estimate until the first echo;
  - `clear` for barge-in; `stop` or a closed socket counts as a hang-up.
- **`telephony` module:**
  - `Calls/connect` with `StreamUrl` and `StreamType=bidirectional`;
  - consent: only retailers in `EXOTEL_TEST_NUMBERS` (env only), and do-not-call is checked
    first; both checks happen before any request to Exotel;
  - a per-call token, stored hashed, in the stream and status URLs;
  - status reports applied once per (call, status);
  - unanswered calls are recorded as `UNANSWERED` or `FAILED_TO_CONNECT`; an answered call is
    settled like any disconnect (M12).
- **Endpoints:** `POST /api/v1/calls/phone`, `GET /api/v1/calls/phone/{id}`,
  `POST /api/v1/calls/phone/{id}/hangup`, `GET /api/v1/calls/channels`, the stream WebSocket
  and the status webhook. The call page gains "Start phone call".

**Acceptance so far:**
- **Met:** the M11 gateway suite passes unchanged against `ExotelTransport`, with Exotel
  simulated from the contract note (`tests/voice/exotel_harness.py`).
- **Met:** a replayed status report changes nothing.
- **Met:** a status report or stream without the call's token is refused (403 / close 1008).
- **Met:** a do-not-call retailer is never dialled.
- **Pending a live call** (owner's credentials, AgentStream enabled, a public address): a
  consented test call ending in an order, and barge-in latency on a phone call.

**Deviation, flagged:** Exotel does not sign webhooks (contract note), so "an unsigned webhook
is rejected" is met with a per-call secret token in the URL Exotel is given, instead of a
signature.

**Twilio added (2026-12-10, owner decision, ADR-017 amendment).** Exotel's AgentStream needed
Exotel to enable it, so the demo phone path uses Twilio:
- **Contract note:** `docs/integrations/twilio.md`, from the official docs.
- **Transport:** `TwilioTransport` on a shared `MediaStreamTransport` base; µ-law conversion
  that matches the ITU reference on all 65,536 samples.
- **Client:** `TwilioClient` places the call with `<Connect><Stream>` TwiML.
- **Signatures:** with `TWILIO_AUTH_TOKEN` set, a Twilio status callback must carry a valid
  `X-Twilio-Signature` as well as the per-call token. This meets "an unsigned webhook is
  rejected" as written.
- **Settings:** `TELEPHONY_PROVIDER` selects the provider; `PHONE_TEST_NUMBERS` (also read as
  `EXOTEL_TEST_NUMBERS`) is the consent list.
- **Tests:** the M11 gateway suite runs against `twilio` as well as `exotel`, `fake` and
  `browser`, with Twilio simulated from its contract note.
- **Small test change:** one gateway test measured the audio sent at a fixed 16 kHz. It now
  measures at the transport's output rate (8 kHz on a phone line). The assertion is unchanged.

**Paused (2026-12-10, owner decision).** M13 is set aside to finish the other milestones first.
Where it stands:
- **Built and tested:** Twilio and Exotel transports, clients, consent allowlist, per-call
  token, signatures, status dedupe, and the call page's phone button; 964 tests pass.
- **Live Twilio (trial account):**
  - calls are placed, and Twilio fetches our `<Connect><Stream>` instructions (HTTP 200);
  - Twilio then ends the call about 2 s later without ever opening the media WebSocket;
  - no error is recorded (the trial account hides Twilio's monitoring API; the per-call
    notifications list is empty).
- **Unresolved:** whether a trial account allows bidirectional Media Streams, and whether the
  trial preamble's key press was given. Next step: an upgraded Twilio account, or a test with a
  confirmed key press and a stream-free `<Pause>` instruction.
- **Network:** this network blocks outbound port 7844, so the Cloudflare quick tunnel only runs
  on a phone hotspot.

### M14 — Reporting and operator console (S–M) — FR-18

**Scope:** `GET /campaigns/{id}/metrics` (attempts, answer rate, conversion, AOV, average SKUs per order, cross-sell acceptance, escalation rate, duration, submission failures, share of calls where the retailer got upset and share upset right after a suggestion); filters by campaign, segment, language and distributor; a call trace view (campaign → attempt → session → tool calls → order) using correlation IDs (NFR-38). Cost per order uses configured per-minute/per-token cost estimates, labelled as estimates.
**Acceptance:**
- Metrics on a seeded set of scenario runs match hand-computed values.
- One call is fully traceable from a single ID.

**Built (2026-12-10, branch `feat/m14-reporting`, stacked on M13):**
- **`reporting` module:** reads only through other modules' services (no cross-module table
  reads). New read-only views:
  - `campaigns.call_records` / `find_call`;
  - `retailers.retailer_facts`;
  - `orders.orders_by_call` / `submission_problems_by_call`;
  - `followups.escalations_by_call` / `callbacks_by_call`;
  - `agent/service.py` (call facts, tool calls, sentiment, correlation lookup);
  - `voice/service.py` (turn timings, which sessions ran over voice).
- **Endpoints:** `GET /reports/metrics`, `GET /campaigns/{id}/metrics`,
  `GET /reports/trace/{any_id}`, and a `/reports` page.
- **Cost:** `COST_PER_CALL_MINUTE_INR` and `COST_PER_AGENT_TURN_INR`, labelled as an estimate.
  Token counts are not recorded, so per-turn is the model-cost proxy.
  **Added 2026-12-10:** cost split into voice and text calls, with `COST_PER_TEXT_TURN_INR` for
  text (model only). A call is voice when `voice.voice_sessions` finds turn timings for it.

**Acceptance:**
- **Met:** metrics on a seeded set of calls match hand-computed values, and filters, cost and
  the empty case are tested (`tests/reporting`).
- **Met:** one call is fully traceable from a single ID: session, attempt, job, order or
  correlation ID.
- **Met:** the number of queries for metrics does not grow with the number of calls.

### M15 — Submission deliverables and demo (M)

**Scope:** documents B–E from the challenge:
- Architecture explanation (from the existing docs plus measured latencies).
- Capacity model for 5 lakh/day: attempts vs connected (D-14), concurrency, provider/model throughput, queue sizing, cost per order. Uses the arithmetic in arch §8 with the measured call durations.
- Business-logic explainer from the M6/M7/M8 rules.
- Business impact assessment.
- Production roadmap: real OMS schema, inventory reservation, consent/recording policy, Redis/queue extraction, more languages.

Also: a demo script, and a rehearsal of all 6 surprise scenarios in random order by voice.
**Acceptance:**
- Every surprise scenario completes live without operator intervention in a rehearsal.
- Each document traces its claims to code, config or measurements.
- Scalability Approach: 2–3 slides explaining how the solution can be scaled from a pilot to 5 lakh retailers across geographies and languages.
Solution Presentation (PDF/PPT): Maximum 5 slides covering the solution architecture, technology stack and key integrations.

**Built (2026-12-10, branch `feat/m15-deliverables`):** `docs/deliverables/`
- **Documents:** B (architecture, capacity model, roadmap to 5 lakh a day), C (business logic),
  D (business impact), E (future roadmap).
- **Demo script** covering the six surprise scenarios.
- **Slides:** the 5-slide solution presentation and the 3-slide scalability approach (`.pptx`
  and PDF).

Each figure is labelled as measured, config, vendor or assumption. The capacity model models
both readings of D-14 (attempts and connected calls).

**Acceptance:**
- **Met:** documents trace their claims to code, config or measurements.
- **Met:** slides delivered (5 + 3).
- **Met:** rehearsal by voice on 2026-12-10 (table in `demo-script.md`). a–d completed.
  e asked how many pieces are in a box, which is the designed clarification (ADR-007).
  f could not book "shaam ko 7 baje": the agent was not told the date and invented one.
  Fixed the same day: the context block now carries the current IST time and the calling
  window, and the prompt asks for a same-day time as `after`. f re-run by voice the same day:
  booked on the first try (next window, 11 Dec 17:00).
---

## 9. Testing strategy

| Layer | What | Where it runs | Key examples |
|---|---|---|---|
| Unit (pure) | Units/numerals, state machine, recommendation scoring, eligibility, language switching, error mapping | Every commit, no DB | Table-driven unit cases; exhaustive state-transition matrix; property tests (Hypothesis) for "never exceeds stock" |
| Integration | Services + Postgres, ingestion, API routes (httpx TestClient), job-table worker | Every commit (Postgres in Docker) | Idempotent submit under concurrency; worker restart durability; loader idempotence |
| Adapter contract | Each adapter's fake and real implementation pass the same interface tests | Fakes every commit; real adapters opt-in (`-m live`) with keys from env | STT returns final + confidence; TTS cancel stops the stream; LLM tool-call round trip |
| Scenario tier 1 | `Call_Scenarios` + surprise scenarios with `FakeLLM` | Every commit | Final-state assertions plus global invariants |
| Scenario tier 2 | Same fixtures with the real LLM over the text channel | On demand / before a demo; pass rate tracked | Language switch, ambiguity, cross-sell non-pushiness |
| Transport contract | One gateway test suite run against `FakeTransport`, `BrowserTransport` (WebRTC) and `ExotelTransport` (WebSocket) | Fake every commit; real transports on demand | Start/stop/hang-up events; format conversion round trip; "clear playback" on barge-in |
| Voice | Audio fixtures through the pipeline; barge-in timing with scripted streams; latency report | On demand | Played/unplayed tracking; first-audible p50/p95 per transport |
| Fault injection | Timeouts, disconnects, duplicate events, unknown submission outcome | Every commit (fakes) | NFR-17 truncated-utterance case |
| Load (later) | Campaign scheduler/job throughput with a fake telephony provider; *not* media scale | Before M15 | Jobs/second, queue lag; inputs to the capacity model |

**Global invariants**, asserted after every integration and scenario test, are the NFR §10 targets made executable:

1. Submitted order == confirmed draft version (100%).
2. No submitted line exceeds mapped-distributor stock (0 violations).
3. 0 duplicate submissions per idempotency key.
4. No order without an explicit confirmation record.
5. No DND retailer has a call attempt.
6. No purchase history in agent output before identity is confirmed.

**Determinism:** the runtime uses the current date, and tests pin the injectable clock to a fixed date (A-10); fixed seeds; the LLM is excluded from CI-gating tests (tier 1 only).
**Test data:** the supplied workbook is the single source; scenario fixtures reference real workbook IDs. No invented retailers or SKUs.

---

## 10. Cross-cutting conventions

- **IDs:** backend-generated, prefixed (`CMP_`, `CALLATT_`, `SESSION_`, `DRAFT_`, `CONF_`, `ORD_`, `CB_`, `ESC_`). Workbook IDs are kept verbatim.
- **Errors:** api_design §12 envelope; codes from its list plus `WRONG_PERSON`, `QUANTITY_AMBIGUOUS`, `SKU_AMBIGUOUS`, `OUT_OF_STOCK`; `retryable` set correctly (NFR-15).
- **Logging:** JSON, correlation IDs on every line. No phone numbers, transcripts or secrets in logs (NFR-36). Logging is asynchronous or buffered so it doesn't add latency on the voice path.
- **Config:** everything tunable is in env/config: attempt limit, thresholds, the cross-sell map, the WebRTC framework settings (incl. STUN/TURN), and provider keys.
- **Versioning:** the API lives under `/api/v1`; the canonical order record carries `schema_version`; the state machine is documented next to its code (NFR-40).

---

## 11. Plan risks

| Risk | Impact | Mitigation |
|---|---|---|
| Sarvam lacks streaming or cancel for some languages, or latency is high | Voice demo quality | M0 spike before M11; the text channel (M8) still demonstrates all business logic; adapter swap per NFR-42 |
| LLM tool-calling is unreliable in Hinglish | Scenario failures | Backend guardrails make errors safe (no bad orders); tier-2 pass-rate tracking; prompt and tool-schema iteration |
| Exotel onboarding or approved numbers are not ready | No PSTN demo | The browser demo is the primary path; M13 is a stretch |
| The WebRTC framework (LiveKit/Pipecat) pulls conversation logic into its own pipeline, or needs a separate deployable | Breaks ADR-001/010; two places that handle interruptions | §5.1 guardrails (transport only; interruptions in our gateway); S4 checks in-process operation before adoption |
| WebRTC connectivity fails on the demo network (NAT/firewall) | Browser demo can't connect | S4 tests beyond localhost; configure a TURN server (or LiveKit Cloud's) before the demo; the text channel (M8) is a fallback |
| Two transports drift in behaviour | Bugs on only one path | Single transport-agnostic gateway; shared transport contract suite (§9) |
| Owner decisions (§7.2) arrive late | Rework | Defaults are chosen to be reversible and isolated in config or adapters |
| Scope creep in UI | Time lost | The UI is a debug-grade console; evaluation weights function over polish |

---

## 12. Immediate next steps

1. Owner reviews the open items in §7.1–7.2 and answers or accepts the defaults for D-3 … D-16 (D-15 inventory staleness and D-16 LiveKit vs Pipecat matter most early).
2. Done: voice transport decision recorded as ADR-017 in `ADR.md`.
3. Run spikes S1–S4 and write the contract notes.
4. Start M1 → M2. These don't depend on any open question.
