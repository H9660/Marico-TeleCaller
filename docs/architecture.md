# System Architecture --- Marico AI General Trade Telecalling Agent

**Status:** Accepted for prototype\
**Version:** 0.1

## 1. Architectural goals

1.  Conduct natural outbound sales conversations with General Trade
    retailers.
2.  Personalise conversations using retailer profile, purchase history,
    and preferences.
3.  Recommend products using explicit business logic and distributor
    inventory.
4.  Capture correct orders with quantity/unit resolution and explicit
    confirmation. 
5.  Keep business-critical decisions and transactions outside the LLM.
6.  Support a path from a functional prototype to the stated scale of
    500,000 outlets called per day.

## 2. Key design principles

-   **Backend owns truth:** Retailer identity, inventory checks, order
    state, confirmation, and submission are backend responsibilities.
-   **LLM is conversational, not authoritative:** The model interprets
    language, asks questions, selects from bounded tools, and verbalises
    results. It does not independently commit transactions.
-   **Scenario is not a tool:** `Call_Scenarios` is used to validate
    behaviour. Tools represent business operations.
-   **Separate live media from asynchronous work:** Audio streaming
    stays on a low-latency path. Campaign events, analytics, and call
    outcomes can use a durable queue/event bus.
-   **Start simple:** A modular Python service and a database are
    sufficient for the prototype. Split services and introduce
    infrastructure only when scale or team boundaries justify it.
-   **Use deterministic rules for transactional correctness:**
    Recommendation eligibility, unit conversion, stock validation, and
    order state transitions should be testable code.

## 3. High-level architecture

``` mermaid
flowchart TD
    OP[Campaign Operator / Admin] --> CS[Campaign & Calling Service]
    CS --> Q[(Durable Calling Queue)]
    Q --> OW[Outbound Call Workers]
    OW --> TP[Telephony Provider / SIP Gateway]
    TP <--> VG[Voice Gateway / Media Session]
    VG <--> VA[Voice Adapter: STT, VAD, Turn Detection, TTS]
    VA <--> AO[AI Sales Agent / Orchestrator]

    AO <--> CM[Retailer Context Service]
    AO <--> RE[Recommendation Service]
    AO <--> IV[Inventory Service]
    AO <--> OS[Order Service]
    AO <--> CB[Callback & Escalation Service]

    CM --> PG[(PostgreSQL)]
    RE --> PG
    IV --> PG
    OS --> PG
    CB --> PG
    VG --> RS[(Redis: Active Session State)]
    AO --> RS

    CS --> EV[Event Bus / Async Events]
    OW --> EV
    VG --> EV
    OS --> EV
    EV --> AN[Analytics / Reporting]
    VG --> OB[Observability]
    AO --> OB
    OS --> OB
```

The diagram is logical. In the prototype, several boxes may be modules
within one FastAPI application rather than separately deployed services.

## 4. Component responsibilities

### 4.1 Campaign and calling service

-   Selects retailers eligible for a campaign.
-   Checks preferred calling window and do-not-call status where
    available.
-   Creates call attempts and backend-generated session identifiers.
    For now the number of call attempts are 3 at max or less 
    if call succeeds. This is default and can be changed with env variables.
-   Enqueues call jobs and applies provider-aware concurrency/rate
    limits.
-   Schedules retries and callbacks according to configured policy.
-   Records outcomes such as answered, unanswered, callback requested,
    order submitted, and escalated.

### 4.2 Telephony provider and voice gateway

-   Connects the outbound telephone call to the agent.
-   Handles call lifecycle events and media transport.
-   Associates provider call IDs with internal call/session IDs.
-   Routes media to the voice adapter.
-   Handles disconnects, timeouts, and provider callbacks/webhooks.

**Protocol distinction:** - SIP is signalling used to establish/manage
telephone sessions. - RTP carries real-time media; SRTP can secure RTP
media. - Browser-based prototype voice may use WebRTC instead. SIP is
not mandatory for every voice interface. - WebSocket may be used for
application signalling/control or streaming interfaces, but is not
itself a telephony protocol.

### 4.3 Voice adapter

Provides a provider-neutral interface for: - Streaming speech-to-text
(STT). - Voice activity detection (VAD). - Turn detection and audio
chunk handling. - Text-to-speech (TTS) or speech output streaming. -
Cancellation/stop operations for barge-in. - Language metadata and
confidence where exposed by provider.

Initial candidate: **Sarvam** for Indian-language STT/TTS, subject to a
proof of concept for language quality, latency, interruption support,
pricing, and API constraints.

### 4.4 AI sales agent / orchestrator

-   Maintains conversation state and current intent.
-   Uses retailer context and tool results to ground responses.
-   Decides when to ask a clarification question.
-   Invokes bounded backend tools.
-   Follows sales conversation policy and escalation rules.
-   Converts structured business results into natural language.
-   Never directly accesses database credentials or bypasses business
    services.
-   Tracks the retailer's sentiment with a `SentimentTracker`
    (`CALM` → `IRRITATED` → `ANGRY` → `ABUSIVE`). It combines
    deterministic signals with the model's judgement, and applies the
    de-escalation policy: selling pauses, apology and options, or
    escalation (ADR-018, FR-19).

The initial implementation can use a custom Python state machine. A
graph orchestration framework can be evaluated later if branching,
retries, durable execution, or human-in-the-loop workflows become
sufficiently complex.

### 4.5 Retailer context service

Retrieves: - Retailer profile and segment. - Preferred language and
calling window. - Retailer-to-distributor mapping. - Purchase history
and relevant preferences.

Structured retailer and purchase data should be queried from PostgreSQL.
A vector database is not required for the initial prototype; add
semantic retrieval only if there is a demonstrated need for unstructured
historical conversation search.

### 4.6 Recommendation service

Initial deterministic approach: 1. Identify previously purchased SKUs.
2. Estimate potential replenishment relevance from average monthly
quantity, last/previous order, and days since last order. 3. Consider
retailer segment, outlet type, and preferences where available. 4. Check
distributor-specific availability. 5. Rank a small set of eligible
suggestions. 6. Return reason codes and relevant quantities/constraints
for the agent to explain.

Historical purchases are signals, not proof of current retailer stock.
The retailer's stated requirement takes precedence over a suggested
quantity.

The service returns no suggestions while the call's selling is paused
because the retailer is upset. It also skips cross-sell and upsell for a
retailer who got upset at a suggestion in a recent call (cooldown,
FR-19).

### 4.7 Inventory service

-   Resolves the distributor from the retailer mapping.
-   Retrieves distributor-SKU availability.
-   Validates requested quantity against the supplied available stock.
-   Revalidates near order submission.
-   Returns structured availability and error information.

The challenge's workbook provides an inventory snapshot. The prototype
can use this snapshot, but the production design should support
reservation/atomic allocation if the distributor system provides it.

### 4.8 Order service

Owns the authoritative order state: - Create/update draft. - Add/remove
lines and replace quantities. - Resolve/validate SKU and selling unit. -
Validate inventory and price. - Calculate illustrative value using
`Distributor_Billing_Price_INR`. - Generate a versioned confirmation
summary. - Submit only after explicit confirmation of the same draft
version. - Use idempotency keys to prevent duplicate submissions.

### 4.9 Callback and escalation service

-   Records callback requests and requested windows.
-   Creates human escalation records with reason and call context.
-   Returns an actual outcome/status to the agent; the agent must not
    claim a callback or escalation has been completed unless the backend
    confirms it.

### 4.10 Data and infrastructure

  -----------------------------------------------------------------------
  Technology                          Initial responsibility
  ----------------------------------- -----------------------------------
  PostgreSQL                          Retailers, products, purchase
                                      history, inventory snapshot, call
                                      records, order drafts/orders,
                                      callbacks/escalations

  Redis                               Active session state, short-lived
                                      cache, coordination where required

  Object storage                      Optional recordings/transcripts
                                      with retention and access controls

  Event bus/queue                     Durable call jobs, callbacks, call
                                      outcomes, analytics events

  Observability                       Structured logs, metrics, traces
                                      and correlation IDs
  -----------------------------------------------------------------------

## 5. Main runtime flows

### 5.1 Outbound call

1.  Campaign service selects an eligible retailer.
2.  It resolves distributor mapping and creates a call attempt/session.
3.  It retrieves retailer context and prepares a minimal context bundle.
4.  A worker initiates the call through the telephony provider.
5.  Provider call events are mapped to the internal session.
6.  On answer, the voice gateway connects the media stream to the voice
    adapter.
7.  The agent greets the retailer in the preferred language.

### 5.2 Conversation and recommendation

1.  Audio is streamed to STT/voice model.
2.  Turn detection determines when the retailer has completed an
    utterance.
3.  The agent interprets intent and extracts relevant entities.
4.  It calls context/product/recommendation tools as needed.
5.  Recommendation service checks history, preferences, segment, and
    distributor stock.
6.  Agent presents a concise suggestion and accepts or declines
    gracefully.

### 5.3 Order capture

1.  Agent extracts SKU, quantity, and unit.
2.  Unit resolver converts only when an explicit SKU-specific mapping
    exists.
3.  Order service updates the draft.
4.  Validation checks product, unit, quantity, price, distributor, and
    stock.
5.  Agent explains validation errors and asks for a corrected quantity
    or choice.
6.  Agent reads back the complete order and asks for explicit
    confirmation.
7.  The confirmation is tied to the exact draft version.
8.  Order service revalidates and submits idempotently.
9.  Agent reports success only after confirmed backend success.

### 5.4 Barge-in/interruption

1.  Voice layer detects new retailer speech while the agent is speaking.
2.  It stops queued playback and cancels generation where supported.
3.  The system reconciles which output was actually played; unplayed
    audio is not treated as heard.
4.  Committed business state remains unchanged.
5.  The new utterance is processed against the current conversation and
    order state.

Suggested conversation states: `LISTENING`, `PROCESSING`, `SPEAKING`,
`INTERRUPTED`, returning to `LISTENING`. Order state is separate from
voice/conversation state.

### 5.5 Callback or escalation

1.  Agent detects callback request or escalation condition.
2.  Backend creates a callback/escalation record.
3.  Backend returns its status and identifier.
4.  Agent communicates only the confirmed result.
5.  Campaign scheduler handles the next action.

### 5.6 Angry or upset retailer (ADR-018)

1.  On each final retailer transcript, the `SentimentTracker` checks the
    deterministic signals in milliseconds: anger and abuse phrases,
    repeated refusals, and how often the retailer interrupts. The model
    may also report sentiment through the `report_sentiment` tool in the
    same turn.
2.  The tracker raises the call's sentiment level straight away. It
    lowers it only after N consecutive calm turns.
3.  At `IRRITATED` or above, the backend pauses selling for the rest of
    the call. Any suggestion on the table is recorded as declined, and
    `get_recommendations` returns `SELLING_PAUSED`.
4.  The level is fed into the agent's instructions for its next reply:
    acknowledge first, be brief, and at `ANGRY` apologise once and offer
    options. If anger persists or the retailer is `ABUSIVE`, the
    escalation flow (5.5) runs.
5.  Order state is untouched. A confirmation still needs a clear yes
    after read-back.
6.  A sentiment event (level, signal, phase) is stored for the call; no
    abusive text is logged.

``` mermaid
stateDiagram-v2
    [*] --> CALM
    CALM --> IRRITATED: irritation signal
    CALM --> ANGRY: anger signal
    IRRITATED --> ANGRY: anger signal
    CALM --> ABUSIVE: abuse signal
    IRRITATED --> ABUSIVE: abuse signal
    ANGRY --> ABUSIVE: abuse signal
    IRRITATED --> CALM: N calm turns
    ANGRY --> IRRITATED: N calm turns
```

Selling stays paused for the rest of the call even if the level drops
back to `CALM`. `ABUSIVE` ends with a polite close and an escalation.

## 6. Order state model

``` mermaid
stateDiagram-v2
    [*] --> EMPTY
    EMPTY --> DRAFT: Add item
    DRAFT --> DRAFT: Add / remove / change quantity
    DRAFT --> VALIDATING: Ready for review
    VALIDATING --> DRAFT: Validation error / correction
    VALIDATING --> AWAITING_CONFIRMATION: Valid
    AWAITING_CONFIRMATION --> DRAFT: Retailer changes order
    AWAITING_CONFIRMATION --> CONFIRMED: Explicit confirmation
    CONFIRMED --> SUBMITTED: Backend submission succeeds
    CONFIRMED --> FAILED: Submission fails
    DRAFT --> CANCELLED: Retailer cancels
    AWAITING_CONFIRMATION --> CANCELLED: Retailer declines
```

A production implementation may add `EXPIRED`, `REQUIRES_REVALIDATION`,
or `SUBMISSION_UNKNOWN` states to handle inventory expiry and ambiguous
network outcomes.

## 7. Deployment evolution

### Prototype

-   One Python/FastAPI backend organised into modules.
-   PostgreSQL for supplied data and business records.
-   Redis optional for active sessions.
-   Browser/WebRTC or an approved telephony sandbox. We will make the first
    testing prototype with browser and will also test with exotel api key [ADR-014]
-   STT/LLM/TTS providers behind adapters.
-   Pytest scenario suite.
-   Docker for reproducible deployment.

### Production direction

-   Horizontally scaled campaign workers.
-   Separate voice/media workers sized by concurrent sessions.
-   Durable queue for call jobs and callbacks.
-   Independently scalable agent/orchestration and business services
    where justified.
-   Managed database/cache and object storage.
-   Provider-aware rate/concurrency controls.
-   Central metrics, logs, traces, alerting, and audit.
-   Load testing against 500,000 call attempts/day assumptions.

Do not put every audio chunk through Kafka. Keep media streaming direct
between the telephony/voice gateway and voice runtime; use the event bus
for asynchronous work and business events.

## 8. Scale estimation

The challenge states a roadmap to 500,000 outlets called in a day. As an
illustrative baseline, assuming an 8-hour calling window:

-   Average call attempts per second = 500,000 / (8 × 3,600) ≈ 17.36.
-   At a 3-minute average connected call, average concurrency ≈ 17.36 ×
    180 = 3,125.
-   At a 5-minute average connected call, average concurrency ≈ 17.36 ×
    300 = 5,208.

These are averages, not capacity guarantees. Real planning must account
for peak periods, answer rate, retries, call duration distribution,
provider limits, and model throughput. Confirm whether the target means
call attempts or successful conversations.


## 9. Risks and mitigations

  -----------------------------------------------------------------------
  Risk                                Mitigation
  ----------------------------------- -----------------------------------
  STT mishears SKU/quantity           Confirm critical entities; use
                                      catalogue-constrained resolution

  Ambiguous box/carton units          SKU-specific conversion mapping;
                                      otherwise ask

  Stale inventory                     Revalidate before submission;
                                      reserve stock in production

  Duplicate order on retry            Idempotency key and unique
                                      submission constraint

  Agent claims order success          Only speak success after backend
  prematurely                         acknowledgement

  Barge-in leaves misleading partial  Stop playback; track
  response                            played/unplayed output; preserve
                                      committed state

  LLM makes unsupported claims        Tool-grounded responses and backend
                                      policy validation

  Provider/model dependency           Adapter interfaces and provider
                                      evaluation

  Call campaign overload              Queue, rate limits, concurrency
                                      controls, and backpressure

  Sensitive call data exposure        Access control, retention,
                                      encryption, and minimal logging

  Agent keeps selling to an angry     Backend pauses selling at
  retailer                            `IRRITATED`; recommendation tools
                                      refuse while paused (ADR-018)

  Sentiment misread (sarcasm, loud    Hybrid signals; level rises fast but
  but friendly speech, regional       falls slowly; a false positive only
  expressions)                        costs a cross-sell, never an order
  -----------------------------------------------------------------------
