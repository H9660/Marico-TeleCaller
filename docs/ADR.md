# Architecture Decision Records (ADRs)

**Project:** Marico AI General Trade Telecalling Agent\
**Status:** All ADRs accepted (2026-12-08)\
**Version:** 0.2

This file records material architectural choices, their context, and
trade-offs. Changing an accepted decision requires a new or superseding
ADR.

------------------------------------------------------------------------

## ADR-001: Separate conversational intelligence from business orchestration

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The product must understand natural speech and conduct a natural sales
conversation, but it must also perform controlled business operations
such as inventory validation, order mutation, confirmation, and
submission. A language model can interpret ambiguous language but should
not be the source of truth for transactional state.

### Decision

Use an AI conversation layer for language understanding and response
generation, with a separate backend orchestrator and business services
for tool execution and policy enforcement.

The LLM may: - Interpret retailer utterances. - Extract candidate
product, quantity, unit, and intent. - Ask clarification questions. -
Select from a bounded set of tools. - Explain validated backend results.

The backend shall: - Resolve retailer identity. - Validate all tool
inputs. - Enforce inventory and order rules. - Maintain authoritative
order state. - Require explicit confirmation. - Submit orders
idempotently.

### Consequences

**Positive** - Limits the impact of hallucinations. - Makes business
rules testable. - Supports provider/model replacement. - Creates a clear
audit trail.

**Negative** - Requires explicit API/tool contracts. - Some
conversational flows need additional backend round trips.

------------------------------------------------------------------------

## ADR-002: Use `Call_Scenarios` as test data, not executable tools

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The supplied `Call_Scenarios` table describes situations such as normal
ordering, ambiguity, stock constraints, language switching, complaints,
callbacks, and escalation. These describe expected behaviours rather
than discrete business operations.

### Decision

Treat `Call_Scenarios` as a scenario-driven test repository. Define
business tools separately, such as `check_inventory`,
`update_order_draft`, `validate_order`, `submit_order`,
`schedule_callback`, and `escalate_to_human`. The full tool list is
maintained in `api_design.md` §13.

The `Call_Scenarios` sheet in `Marico_Synthetic_Data.xlsx` is the
**ground truth** for scenarios: 19 scenarios, `CS01`–`CS19`. Where the
challenge PDF or the workbook README mention 20 scenarios, the sheet
takes precedence. The challenge's live surprise scenarios are tested in
addition to these.

**Amendment (2026-12-08): project scenarios and database storage.**
- Behaviours the sheet does not cover get project-authored scenarios with
  the `EX` prefix (first: `EX01`–`EX03`, angry and abusive retailers;
  ADR-018). They live in a versioned repository file. The supplied
  workbook is never edited, so it stays exactly as Marico provided it.
- Workbook and project scenarios are loaded together into the
  `call_scenarios` table, each tagged `WORKBOOK` or `PROJECT`. The table
  is a test catalogue for fixtures and coverage reporting. The runtime
  agent never reads it, and a scenario never becomes a tool.

### Consequences

**Positive** - Separates test coverage from runtime capabilities. -
Avoids creating a tool for every scenario. - Allows multiple scenarios
to exercise the same tool sequence. - Makes automated regression testing
straightforward.

**Negative** - Requires scenario fixtures and expected outcomes to be
modelled explicitly.

------------------------------------------------------------------------

## ADR-003: Backend-managed identity and outbound call sessions

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The product initiates outbound calls. A browser login/session-storage
customer ID is not a reliable identity mechanism for a telephone call
and is not necessarily available to the retailer.

### Decision

The campaign/calling backend shall create an internal call attempt and
call-session ID, associate it with the selected retailer, and map the
telephony provider's call ID to that session. The agent retrieves
retailer context through this trusted session mapping.

A browser-based prototype may simulate call initiation, but the backend
identity contract should remain the same.

For now we are keeping max call attempts at **3** or less if they fail.

**Amendment (2026-12-08, owner decision, M7):** only outreach counts toward the cap: the
first call and its retries. A callback the retailer asked for is not counted, so it can still
happen after three outreach attempts. An unanswered callback is not retried automatically.

### Consequences

**Positive** - Works for actual outbound telephony. - Avoids trusting
client-supplied retailer identity. - Supports audit and call outcome
correlation.

**Negative** - Requires call-session lifecycle and provider-ID mapping.

------------------------------------------------------------------------

## ADR-004: Maintain an authoritative backend order state machine

**Status:** Accepted\
**Date:** 2026-12-08

### Context

Retailers may change quantities, add/remove products, or interrupt the
agent during order capture. Conversation history alone is not a reliable
representation of the current order.

### Decision

Maintain an order draft in the backend with versioned state transitions:

`EMPTY → DRAFT → VALIDATING → AWAITING_CONFIRMATION → CONFIRMED → SUBMITTED`

Additional outcomes include `CANCELLED` and `FAILED`. The backend owns
line items and draft version. Updating a line replaces its quantity
unless the retailer explicitly asks to add more.

Confirmation applies to an exact draft version. Any subsequent change
requires revalidation and a new read-back/confirmation.

### Consequences

**Positive** - Prevents stale quantities and accidental additive
updates. - Supports auditability and reliable retries. - Makes
confirmation semantics explicit.

**Negative** - Requires state-transition validation and optimistic
concurrency/version checks.

**Amendment (2026-12-08, M5): CONFIRMED -> DRAFT.** The decision text says "any subsequent
change requires revalidation and a new read-back", but the state diagram has no edge from
`CONFIRMED`. The text is followed: a retailer can change the order after saying yes and
before submission. The draft moves back to `DRAFT`, its version increases, and the confirmation
no longer matches. Submission still requires `CONFIRMED` at the same version, so an
unconfirmed change cannot be submitted. Recorded in `backend/app/orders/state.py`. Owner
review: confirm this is the intended behaviour, or require a re-read in the same turn instead.

------------------------------------------------------------------------

## ADR-005: Require explicit confirmation and idempotent order submission

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The challenge requires the agent to read back the complete order and
obtain explicit confirmation before finalising it. Network retries or
provider timeouts could otherwise create duplicate orders.

### Decision

The order service shall submit only a valid, explicitly confirmed draft
version. Submission shall require an idempotency key and return the
original result for a repeated request with the same key.

The agent shall claim success only after receiving a successful backend
acknowledgement.

### Consequences

**Positive** - Reduces accidental or duplicate orders. - Aligns with the
explicit-confirmation requirement. - Handles retry ambiguity more
safely.

**Negative** - Requires idempotency storage and clear handling of
unknown submission outcomes.

**Amendment (2026-12-10, M12): unknown submission outcomes.** A timeout from the order system
means the order may or may not have reached it.
- **Retry with the same key.** The backend retries with the same key (three attempts in all).
  The key is derived from the draft and its version, never chosen by the model.
- **Pending submission.** If no attempt is answered, the draft stays CONFIRMED and is marked
  `SUBMISSION_PENDING`:
  - it cannot change until it is settled;
  - the retailer is told it will be confirmed shortly, never that it is placed;
  - a person is alerted (escalation `ORDER_SUBMISSION_PENDING`);
  - the app retries it in the background with the same key (`SUBMISSION_RETRY_SECONDS`,
    default 60 s, or `POST /api/v1/orders/retry-pending`).
- **Dropped call after a yes.** A call that drops after a confirmed yes but before submission
  is treated the same way: the retailer confirmed that exact version.
- **Not retried.** Business failures (stock gone, rejection) are never retried.

This relies on one requirement of the real order system, to be confirmed in its contract note
(plan D-3): an order sent again with the same key is not placed twice, and the first answer is
returned. The mock order system behaves this way.

------------------------------------------------------------------------

## ADR-006: Keep recommendation logic deterministic in the initial prototype

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The challenge requires personalised replenishment, cross-sell, and
upsell recommendations. The supplied data includes purchase history,
retailer preferences, product catalogue, and distributor inventory.
Recommendation decisions must be explainable and constrained by
available stock.

### Decision

Implement an initial deterministic recommendation service using
available structured data: - Historical SKU purchases and quantities. -
Average monthly quantity and days since last order. - Retailer
segment/outlet type and preferences where present. -
Distributor-specific inventory. - Explicit eligibility and ranking
rules.

The LLM may explain or conversationally present the result, but it shall
**not** be the sole authority for product eligibility or suggested
quantities. Suggested quantities are prompts for discussion, not
automatic order quantities.

Later on we can also recommend the retailer some new items that he/she does not orders but might be of use to them.

### Consequences

**Positive** - Explainable and reproducible. - Easier to test against
the synthetic dataset. - Prevents unsupported recommendations.

**Negative** - Less adaptive than a trained recommendation model. - Rule
thresholds need calibration and may initially be simple.

**Amendment (2026-12-09, M11 live calls): the backend decides when to suggest.** In every live
browser call the model never called `get_recommendations`, so no suggestion was ever made.
The backend now attaches the engine's suggestions (at most two: a replenishment and, where
there is one, one cross-sell, plan A-7) to the result of the call's first valid
`validate_order`, which always precedes the read-back, and logs them. It does so only once
per call, only to a retailer whose identity is confirmed, who is calm and whose selling is not
paused, and never on a call with a previous-order complaint. The model still words the
suggestion; `get_recommendations` remains available.

------------------------------------------------------------------------

## ADR-007: Resolve colloquial units through explicit catalogue mappings

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The challenge explicitly tests expressions such as "10 boxes instead of
10 pieces". Product pack sizes and selling units may vary by SKU.
Guessing a conversion can materially alter an order.

### Decision

Use a SKU-specific unit mapping supplied by product/catalogue data.
Convert only when the mapping is explicit. If a mapping is missing or
ambiguous, ask the retailer to clarify. Store canonical quantity and
unit in the order draft, retaining the spoken unit/resolution metadata
for audit where appropriate.

**Supplied data:** `Product_Master.Selling_Unit` holds only each SKU's
base selling unit (`piece`, `1-litre pack`, `5-litre pack`, `sachet`).
The workbook contains **no** box/carton/case/peti conversion. Therefore:

-   Quantities are stored as an integer count of the SKU's
    `Selling_Unit`.
-   For box/carton/case/peti, or any unit without an explicit mapping,
    the agent **always asks the retailer** for the quantity in the
    selling unit. It never assumes a pack size.
-   If the retailer states the pack content ("ek box mein 24 piece"),
    the backend (not the LLM) does the multiplication, and the result is
    read back in selling units before it is added. This retailer-stated
    mapping applies only to that call and is never stored as catalogue
    data.
-   Litre quantities for litre-packed SKUs convert only when the SKU is
    resolved and the quantity divides evenly by the pack size. Per the
    workbook README, Saffola Gold 10 litres = 10 × 1-litre packs.
    The read-back states the pack explicitly.

We also need number-word mappings per language, e.g. `das` = 10 in
Hindi. These are maintained as data and extended per language.

### Consequences

**Positive** - Prevents incorrect quantities. - Makes unit conversion
testable. - Supports regional/colloquial language handling without
trusting free-form model arithmetic.

**Negative** - Requires complete, maintained unit-conversion data. -
Some conversations will need an extra clarification turn.

**Amendment (2026-12-12, from a live call): a stated pack size must be the retailer's.** On a
call the retailer said "10 box" three times and never gave the box's content. The agent model
asked a leading question ("I need to confirm that 10 boxes means 10 pieces"), passed
`retailer_stated_units_per_pack: 1` to the quantity tool although nobody had said it, and wrote
the line itself as "10 pieces, EXPLICIT". The order was placed for 10 pieces. The backend had
trusted the model's claim about what the retailer said, against ADR-001. Two rules now hold:

- `retailer_stated_units_per_pack` is accepted only if that number is in the retailer's own
  words this turn (not counting the box count or a pack size such as "200 ml"). Otherwise it is
  ignored, the result says so, and the box quantity stays unresolved.
- While a box quantity for a product is unresolved, no order line can be written for that
  product (`PACK_SIZE_UNKNOWN`). It is cleared when the quantity is resolved: the retailer
  states the pack content, or gives a plain count ("just 10 pieces").

The prompt also forbids stating, assuming or suggesting a pack size, and asks the agent to
ask neutrally, once. The pure check is `units/stated.py`; the open question is kept per call in
`conversations.pending_packs`. Catalogue-held case sizes (a reference table supplied by Marico)
are a possible later step; they would still be read back in pieces.

------------------------------------------------------------------------

## ADR-008: Validate distributor inventory at recommendation and submission stages

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The challenge states that the retailer-to-distributor mapping must be
used and that the agent must not accept quantities above
`Available_Stock_Units`. The supplied inventory is a snapshot and may
become stale.

### Decision

Use mapped distributor inventory when filtering recommendations and
validating order drafts. Revalidate close to submission. In production,
prefer an inventory reservation or atomic allocation API if available.
If the source only provides snapshots, communicate the limitation and
handle stock changes as a submission failure requiring retailer
confirmation of a revised order.

### Consequences

**Positive** - Respects the supplied business rule. - Reduces
stale-stock errors. - Provides a path to production inventory
consistency.

**Negative** - Revalidation adds latency. - True stock guarantees
require distributor-system support.

------------------------------------------------------------------------

## ADR-009: Separate live media streaming from asynchronous campaign/event processing

**Status:** Accepted\
**Date:** 2026-12-08

### Context

Voice interaction is latency-sensitive. Campaign scheduling, callbacks,
call outcomes, and analytics are asynchronous workflows and need
durability.

### Decision

Keep the live audio/media path direct between the telephony/voice
gateway and voice runtime. Use a durable queue/event bus for campaign
jobs, retries, callbacks, call lifecycle events, order events, and
analytics. Do not route every audio chunk through Kafka or another
durable event bus.

### Consequences

**Positive** - Avoids unnecessary latency in the audio path. - Provides
durable processing for background work. - Allows campaign and analytics
workers to scale independently.

**Negative** - Requires separate operational patterns for real-time
media and asynchronous events.

------------------------------------------------------------------------

## ADR-010: Use a modular monolith for the initial prototype

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The challenge prioritises a functional prototype and business logic.
Premature microservices, Kubernetes, Kafka, and vector databases would
increase implementation and operational complexity before requirements
are validated.

### Decision

Start with a modular Python/FastAPI application with clear
modules/interfaces for campaigns, voice sessions, context,
recommendations, inventory, orders, callbacks, and escalation. Use
PostgreSQL as the primary structured store. Add Redis only where active
session/cache needs justify it. Introduce queues and independently
deployed workers as the scale requirements demand.

### Consequences

**Positive** - Faster implementation and easier local testing. - Clear
module boundaries preserve a future service-extraction path. - Lower
operational overhead.

**Negative** - A single deployment has a shared release boundary. -
Requires discipline to keep module dependencies clean.

------------------------------------------------------------------------

## ADR-011: Use PostgreSQL for structured business data; defer vector database

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The supplied data is structured: retailers, products, purchase history,
preferences, distributor inventory, and scenarios. These are best
retrieved with relational queries. Semantic retrieval of old
conversations is not a demonstrated initial requirement.

### Decision

Use PostgreSQL for structured business records and order state. Use
Redis for active session state or short-lived cache if needed. Defer
vector storage until unstructured conversation retrieval is required and
measured to add value. Store recordings/transcripts in object storage
only if collected and governed by retention/access policy.

Regarding the object storage part, its upto us if we want to store them or not. But it should not break rest of the pipeline.

### Consequences

**Positive** - Simple, consistent data model. - Avoids unnecessary
infrastructure. - Keeps transactional records queryable and auditable.

**Negative** - Semantic search over long historical transcripts would
require a later extension.

------------------------------------------------------------------------

## ADR-012: Use streaming STT → LLM → TTS for the initial voice prototype

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The challenge explicitly expects the architecture explanation to cover
speech-to-text, text-to-speech, language model, conversation logic,
recommendation engine, and data integration. A modular pipeline also
makes each stage measurable and replaceable.

### Decision

Start with streaming STT, LLM orchestration, and streaming TTS behind
provider adapters. Evaluate an Indian-language provider such as Sarvam
for Hindi and other target languages. Run a proof of concept for
language quality, first-audio latency, interruption/cancellation
behaviour, cost, and API limits before final provider selection.

Native speech-to-speech may be evaluated later, but is not required for
the first prototype.

### Consequences

**Positive** - Clear separation of responsibilities. - Easier debugging
and per-stage latency measurement. - Matches the challenge's stated
architecture deliverable.

**Negative** - Pipeline latency may be higher than a well-integrated
native speech-to-speech system. - Text/audio synchronisation and
cancellation need careful handling.

------------------------------------------------------------------------

## ADR-013: Treat interrupted output as unplayed, not as reusable completed content

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The agent should not store the call details 

### Decision

On barge-in, stop playback and cancel generation where supported. Track
the response as interrupted and preserve committed business state. If
the retailer asks again, regenerate from current authoritative state.
Cache stable underlying data (for example, product catalogue facts) with
suitable invalidation/TTL rather than caching arbitrary partial
conversational audio. Dynamic data such as inventory and order status
must not be served from stale cache.

### Consequences

**Positive** - Avoids replaying incomplete or stale responses. -
Maintains consistency with current order and inventory state. - Still
allows safe caching of stable data.

**Negative** - Repeated questions may incur additional model or tool
calls.

------------------------------------------------------------------------

## ADR-014: Design for 500,000 call attempts/day, validate with workload assumptions

**Status:** Accepted\
**Date:** 2026-12-08

### Context

The challenge asks for a roadmap to scale to 500,000 outlets called in a
day. The exact definition (attempts versus answered/completed calls),
calling window, retry policy, and average duration are not specified.

### Decision

Design campaign scheduling and call initiation as horizontally scalable
workers fed by a durable queue. Scale voice/media workers based on
concurrent active calls and provider/model limits. Keep analytics
asynchronous. Produce a capacity model with explicit assumptions and
validate it using load tests.

An illustrative 8-hour window implies about 17.36 call attempts/second
on average. At 3- and 5-minute average connected durations, rough
average concurrency would be about 3,125 and 5,208 respectively; peak
capacity will be higher.

We will use the exotel web-socket streaming api https://docs.exotel.com/exotel-agentstream/ for persistence connection

and the Exotel Bidirectional Voicebot Applet with it.

updated-extension-guide-working-with-the-stream-and-voicebot-applet?https%252525253A%252525252F%252525252Fdocs.exotel.com%252525252Fexotel-agentstream%252525253F_gl=1*mc6zdw*_gcl_aw*R0NMLjE3NzMzOTM0MzQuQ2p3S0NBanc2ODdOQmhCNEVpd0FRNjQ1ZGluWEVGR1R5VkpEeTBuY19Zanpad2VQUG5RaHBhNklhR1lIXzhzc042TG5UcFpsaUMta1dSb0NWTU1RQXZEX0J3RQ..*_gcl_au*MTQ5ODE5MTAwNS4xNzczMTIzNzcy*_ga*MTc4MjAxMjI3OC4xNzc1NjQ2MDU1*_ga_VGJ56BFYBZ*czE3NzU3MTQ0MzIkbzExOCRnMSR0MTc3NTcxNDQzMiRqNjAkbDAkaDM3Mjk5MzI4%252525252F%252525252C1*mc6zdw*_gcl_aw*R0NMLjE3NzMzOTM0MzQuQ2p3S0NBanc2ODdOQmhCNEVpd0FRNjQ1ZGluWEVGR1R5VkpEeTBuY19Zanpad2VQUG5RaHBhNklhR1lIXzhzc042TG5UcFpsaUMta1dSb0NWTU1%2F%2F%2F&utm_source=chatgpt.com

### Consequences

**Positive** - Makes the scale requirement concrete. - Separates call
scheduling throughput from concurrent media capacity. - Avoids claiming
an unvalidated capacity number.

**Negative** - Requires provider limits, answer rates, retry policy, and
traffic distribution to be known for accurate sizing.

------------------------------------------------------------------------

## ADR-015: Support dynamic language detection and switching during calls

**Status:** Accepted  
**Date:** 2026-12-08

### Context

Customers may switch languages during a conversation or use multiple languages within a single utterance (code-switching). The voice agent must detect these changes and adapt its responses without losing conversation context.

Relying exclusively on an LLM for language detection introduces additional latency and inference cost. A fixed conversation language cannot accommodate multilingual customers.

### Decision

Introduce a dedicated `LanguageManager` component that maintains a `language_state` for each active conversation, including `current_language`, `previous_language`, `detected_language`, `preferred_language`, and detection confidence.

Use a hybrid language detection strategy:

- Use multilingual ASR language metadata as the primary detection signal.
- Use static text-based language detection when ASR metadata is unavailable or unreliable.
- Use LLM-based classification as a fallback for ambiguous utterances and code-switching.

Switch languages immediately when the customer explicitly requests a supported language. For implicit language changes, use confidence thresholds and consecutive detection signals to avoid switching because of isolated words or expressions.

Propagate the selected language to the LLM and TTS components while preserving conversation history and customer context. Treat code-switching separately from conversation-level language changes.

### Consequences

**Positive**
- Supports dynamic language switching during ongoing calls.
- Reduces unnecessary LLM calls and associated latency.
- Handles multilingual and code-switched conversations.
- Keeps language-specific logic isolated from the agent orchestration.
- Allows additional Indian languages to be introduced incrementally.

**Negative**
- Requires additional language state management and detection logic.
- Detection accuracy depends on ASR quality, audio conditions, and language support.
- Confidence thresholds and switching policies require experimentation.
- ASR and TTS providers may have different levels of support across languages.

**Amendment (2026-12-09, owner request after live calls): the agent model may report an explicit
request.** A retailer speaking Gujarati asked for Hindi in Gujarati words; the word lists did not
know Hindi's name in Gujarati script, so the call stayed in Gujarati while the model answered in
Hindi on its own. Two changes:

- The word lists name Hindi and English in every supported script.
- A `switch_language` tool lets the agent model report a request the lists still miss, in any
  wording or script ("I only speak Hindi"). The backend checks that the language can be spoken
  and switches at once (reason `EXPLICIT`, source `MODEL`), so the same reply, the speech
  recogniser and the voice all move to it. It is refused on the greeting, before the retailer
  has said anything.

This adds no model call: the agent model already reads every turn. The deterministic request
check still runs first, and implicit switching (two turns in a new language) stays
deterministic. The model is told to call the tool only when the retailer asks.

**Amendment (2026-12-10, owner request after live calls; on trial behind a setting): the reply
follows the retailer's language in the same turn.** With the two-turn rule, the first reply
after a retailer changed language was still in the old language, and the call sounded mixed.
With `LANGUAGE_FOLLOWS_MODEL=true`:

- The agent model is told to reply in the language of the retailer's last message, and to keep
  the call's language when that message has no clear language ("ok", a number, a product
  name) or mixes it with English. It begins each reply with a marker, `[lang: English]`.
- The backend reads the marker and switches at once (reason `FOLLOWED`, source `MODEL`), so
  the same reply, the speech recogniser and the voice all move to it. The marker is removed
  before the reply is spoken or stored. A missing marker, or a language that cannot be spoken
  (plan D-8), changes nothing.
- Explicit requests, the `switch_language` tool and the D-8 "Hindi or English?" choice work as
  before. The deterministic signals still run and are recorded; only the two-turn implicit
  switch is off.

This adds no model call and no latency: the agent model already reads every turn, and the
reply is complete before it is spoken. It removes one: the classifier fallback for ambiguous
turns is not asked in this mode. At 5 lakh calls a day (about 4 million agent turns) the cost
is the marker, a few output tokens per reply, and the database work is the one language row
the turn already updates. The default stays the rules (`false`) until live calls
show the model's choice is reliable.

Any-to-any switching needs the speech recogniser to hear the new language too: with a fixed
`language_code` it listens in the call's language and can garble the first sentence of
another. With `SARVAM_STT_AUTO_LANGUAGE=true` it detects every utterance (measured live on all
10 languages and Hinglish, `docs/integrations/sarvam.md`), keeps one socket for the call, and
its detected language is passed to the model ("Speech recognition heard Marathi"), which
matters where two languages share a script (Hindi and Marathi, Bengali and Assamese).

**Reply language checked against the language heard (2026-12-12, from a live call).** On a call
the retailer spoke Gujarati ("I do not understand you, I know Bengali") and the model answered in
Bengali: it read the language they talked about as the language to use, and kept to its own
earlier replies. The model's mark alone is therefore not trusted when the recogniser disagrees.
In the `LANGUAGE_FOLLOWS_MODEL` mode:

- The model is told the language detected in the last message every turn (not only when the
  recogniser was sure), and to go by the language the words are in, not the language they
  mention.
- If the reply's language (its mark, or the call's language if unmarked) differs from the
  language detected in an utterance of at least three words, and the retailer did not ask for a
  language that turn, the backend asks the model once to say the same thing again in the heard
  language. That is one extra model call, made only on a disagreement. If the redo fails or is
  still in another language, the first reply stands and the log records the disagreement.
- Shorter utterances ("haan", "ok") are never used to override the model: the recogniser is
  often sure about a single word and wrong. A requested language is never second-guessed.

The decision rule is a pure function (`language/agreement.py`).

**Language turn log (2026-12-12).** To see the decision turn by turn, `LANGUAGE_LOG_FILE` writes
one line per turn to a file, flushed at once so it can be followed live: session, turn, the
language heard (with its source and confidence), the language the model marked its reply with,
the language spoken, and any switch with its reason. It holds language names only, never what
was said or any contact ID. Under compose it appears on the host as `logs/log.txt`.

------------------------------------------------------------------------

## ADR-016: Define the order format that the agent should follow for the distributor system

**Status:** Accepted  
**Date:** 2026-12-08

### Context

The voice agent must convert retailer conversations into structured orders and submit them to the distributor's existing system.

Although the agent may correctly understand the retailer's requested products and quantities, the distributor system may require a specific schema, mandatory fields, product identifiers, and quantity formats.

An agreed order format is therefore necessary to ensure that orders are submitted correctly and consistently.

### Decision

Define a standardized internal order representation that the agent must populate after confirming the retailer's order.

The order should capture essential information such as retailer identification, product or SKU identifiers, quantities, units, and any other mandatory order fields.

Before submission, validate the generated order against the distributor's required schema. Map the internal representation to the distributor's expected API payload and submit it through the supported integration interface.

Here is a sample that we can follow though some brainstorming might be required here.

`{
  "retailer_id": "R123",
  "order_items": [
    {
      "product_id": "P101",
      "quantity": 10,
      "unit": "packets"
    },
    {
      "product_id": "P205",
      "quantity": 5,
      "unit": "cartons"
    }
  ],
  "delivery_date": "2026-12-09"
}`

### Consequences

**Positive**
- Ensures consistent and structured order generation.
- Reduces invalid or incomplete order submissions.
- Separates conversational understanding from distributor-specific integration.
- Makes it easier to support multiple distributor systems through schema mapping.

**Negative**
- Requires access to the distributor's API documentation and order schema.
- Schema changes may require updates to the mapping and validation logic.
- Additional validation may introduce some submission latency.

------------------------------------------------------------------------

## ADR-017: Use WebRTC for browser audio and Exotel WebSocket streaming for phone audio, behind one Voice Gateway

**Status:** Accepted  
**Date:** 2026-12-08

### Context

The prototype is tested first in a browser and then over real phone
calls through Exotel (architecture §7, ADR-014). The two paths carry
audio very differently. A browser needs real-time media transport with
connection setup and NAT traversal (STUN/TURN). A phone call through
Exotel delivers audio over Exotel's bidirectional WebSocket stream. The
conversation, language handling and business logic must be the same on
both paths and must stay inside the modular monolith (ADR-001, ADR-010).

### Decision

The application will support two audio communication paths sharing a
common Agent Orchestrator:

**1. Browser-based voice interactions**
- Use WebRTC to stream microphone audio from the browser to the backend and return generated speech to the browser.
- Use LiveKit or Pipecat to manage real-time media transport, connection establishment, and STUN/TURN handling.
- Maintain low-latency, bidirectional audio streaming.

**2. Telephone-based voice interactions**
- Use Exotel's bidirectional WebSocket audio streaming to receive customer audio and send generated speech over the active phone call.
- WebRTC is not required for this communication path.
- Handle Exotel-specific audio formats and WebSocket message protocols in the Voice Gateway.

**3. Common backend architecture**
- Implement a Voice Gateway responsible for audio sessions, buffering, format conversion, and interruptions.
- Communicate with STT and TTS providers such as Sarvam through WebSockets wherever supported.
- Use streaming APIs for LLM communication to enable incremental response generation.
- Route both browser and telephone interactions to the same Agent Orchestrator.
- Keep conversation management, language detection, product and inventory lookups, and order processing as internal modules within the modular monolith.
- Do not deploy these modules as independent microservices.

**Implementation constraints**
- **Transport only.** LiveKit/Pipecat are used for media transport and connection setup only. Their built-in LLM, tool or agent features are not used for conversation or business behaviour; that stays with the Agent Orchestrator (ADR-001). Interruption handling is owned by the Voice Gateway. A framework's VAD or turn detection may be reused inside the gateway, behind our interfaces.
- **One gateway, two transports.** A browser (WebRTC) transport and an Exotel (WebSocket) transport map their wire formats onto the same internal audio frames and control events (start, audio, clear playback, stop, hang-up). Everything downstream of the gateway is transport-agnostic.
- **No assumed contracts.** The Exotel transport is built only from Exotel's official streaming documentation, recorded as a contract note before implementation.
- **The LiveKit vs Pipecat choice is open.** It is made after a proof of concept covering latency, stop-playback control, raw-frame access, whether it runs inside the application process, TURN needs beyond localhost, and Windows development support. LiveKit requires a LiveKit server (self-hosted or LiveKit Cloud); that is acceptable as external media infrastructure, but application modules stay in the monolith.

**Amendment (2026-12-08, owner decision D-16): Pipecat.** The browser transport uses Pipecat's SmallWebRTC transport (`pipecat-ai[webrtc]`), on the evidence of spike S4 (`docs/integrations/webrtc.md`):
- signalling and media run inside the FastAPI process with no media server, so the deployable stays one (ADR-010);
- the gateway sees PCM16 frames in and out and one interruption call that drops queued playback. Stop-to-silence was p50 216–323 ms in the spike.

Consequences of the choice:
- **No native Windows development.** Smart App Control blocks aiortc's SRTP binding, so the voice transport is developed and tested in Docker (Linux) and CI. Pipecat is an optional dependency imported only by the browser transport.
- **A TURN relay (coturn) is part of the setup** for Docker Desktop and for any demo over the internet. Its credentials come from settings.
- **Capacity:** one browser call costs about a fifth of a CPU core. The browser path is for the demo; volume goes through Exotel.
- **LiveKit was not spiked.** It stays the fallback if Pipecat's WebRTC proves unreliable on real networks.

### Consequences

**Positive**
- The same conversation and business logic serves the browser demo and real phone calls.
- WebRTC gives the browser path proper real-time media handling and NAT traversal without custom code.
- Telephony-specific concerns stay isolated in the Voice Gateway and the telephony module.
- Providers and transports can be replaced without touching business logic (NFR-42).

**Negative**
- Two transports must be built, tested and kept consistent.
- A WebRTC framework adds a dependency, and possibly external infrastructure (a LiveKit server or a TURN server).
- Interruption handling must work across two transports with different playback-control semantics.
- The framework's own agent pipeline must be deliberately left unused, so it doesn't overlap with the orchestrator.

**Amendment (2026-12-10, owner decision): Twilio carries the demo's phone calls.** Exotel's
streaming feature (AgentStream) must be enabled by Exotel, which held up the demo. Phone calls
now go through Twilio's bidirectional Media Streams instead:
- `<Connect><Stream>` to the same per-call WebSocket path;
- µ-law at 8 kHz, converted to and from PCM16 in the transport;
- Twilio signs its webhooks, and the backend checks the signatures.

The decision itself is unchanged: one Voice Gateway, transports that map onto the same internal
events, and contracts taken only from the provider's official docs
(`docs/integrations/twilio.md`, written before the code). The Exotel transport and client stay,
built and tested against `docs/integrations/exotel.md`, and `TELEPHONY_PROVIDER=exotel` selects
them. Both providers share one media-stream transport base, and the same gateway test suite
runs against each.

Scale (ADR-014) and per-minute cost for production are not settled by this choice. Revisit
before production: Exotel is India-first; Twilio is used here for the demo.

------------------------------------------------------------------------

## ADR-018: Detect retailer sentiment every turn and enforce de-escalation in the backend

**Status:** Accepted  
**Date:** 2026-12-08

### Context

Retailers can get irritated or angry at any point in a call. Common
triggers are being called at a bad time, repeated questions, a complaint
about a past order, or a cross-sell they didn't want. An agent that keeps
selling, repeats a declined suggestion or argues damages the retailer
relationship, which is the very thing the channel is meant to build.

A prompt instruction alone ("be polite if the retailer is angry") is not
reliable enough: the model may still call `get_recommendations` or
rephrase a declined offer. Running a separate sentiment-classifier model
call on every turn would add latency to the voice path (NFR-49).

### Decision

1.  **Per-call sentiment state** in a `SentimentTracker` inside the agent
    module, at one of four levels: `CALM`, `IRRITATED`, `ANGRY`,
    `ABUSIVE`. The level rises immediately on a signal. It falls only
    after N consecutive calm turns (configurable), so one polite sentence
    doesn't restart the selling.
2.  **Hybrid detection**, with no extra model round trip:
    -   *Deterministic signals* on each final transcript: a maintained
        lexicon of anger and abuse phrases in Hindi, Hinglish and English
        (extensible per language, kept as data), repeated refusal of the
        same suggestion, and a high rate of interruptions of the agent.
    -   *Model judgement*: the agent model reports what it perceives
        through a bounded `report_sentiment` tool in the same turn.
    -   *Acoustic emotion*, only if the STT provider exposes it (to be
        checked in spike S2). Optional, never required.
    -   The tracker takes the **highest** level from all the signals.
3.  **Backend-enforced effects**, following ADR-001: the model talks,
    the backend enforces.
    -   `IRRITATED` or above pauses selling for the rest of the call.
        `get_recommendations` and suggestion tools return
        `SELLING_PAUSED`, and any suggestion on the table is recorded as
        declined.
    -   `ANGRY`: the agent's next-turn instructions require one apology,
        brevity and clear options (finish the requested order, a
        callback, or a human). If anger persists after that attempt, the
        agent offers escalation.
    -   `ABUSIVE`: the agent stays polite and stops sales. It creates an
        escalation (`ABUSIVE_LANGUAGE`), offers a human callback and
        closes the call politely.
    -   Sentiment never changes committed order state. An angry or
        sarcastic "yes" does not count as explicit confirmation (ADR-005).
4.  **Cooldown**: if the retailer got upset at a suggestion, cross-sell
    and upsell are skipped for them for `CROSS_SELL_COOLDOWN_CALLS` later
    calls (default 1).
5.  **Records**: each level change is stored as a structured call event
    (level, signal type, conversation phase). No abusive text goes into
    logs or events (NFR-50).
6.  **Tests**: project scenarios `EX01` (anger during the call), `EX02`
    (anger at a cross-sell) and `EX03` (abusive language) are added under
    the ADR-002 amendment.

### Consequences

**Positive**
- The agent can't keep selling to an upset retailer, even if the model
  misjudges the situation.
- There is no added latency: the deterministic checks are cheap, and the
  model's judgement arrives in the same turn.
- The rules are deterministic and testable, and the "annoyed after a
  suggestion" metric shows when cross-selling is hurting relationships.

**Negative**
- The lexicon needs upkeep for every supported language and regional
  expression.
- Sarcasm, banter and loud-but-friendly speech can be misread. The
  rise-fast/fall-slow design means a false positive only costs a
  cross-sell, never an order, but it does cost some selling
  opportunities.
- Thresholds (N calm turns, the interruption rate) need calibrating
  against real calls.

**Amendment (2026-12-13, owner request): one rude line does not end the call.** Decision 3 closed
the call on the first abusive turn. The word list cannot tell abuse from banter, or from words
said to someone else in the shop, so a good call could be cut short. Now:

-   On an `ABUSIVE` turn the call continues. Selling stays paused (as for `IRRITATED` and above),
    the order can still be built, confirmed and submitted, and the agent offers a person once.
    The backend refuses to end or hand over the call on that turn unless the retailer asked for
    a person (`CALL_CONTINUES`).
-   Abusive turns are counted per call (`conversations.abusive_turns`; a turn counts once,
    whether the word list or the model reports it). On the third, the earlier behaviour applies:
    sales stop, an `ABUSIVE_LANGUAGE` escalation is created and the call is closed politely.

The threshold (three) is a starting value to be tuned on real calls. EX03 now uses three turns;
its pass criteria are unchanged.

------------------------------------------------------------------------

## ADR-019: Provider-agnostic model interface, with a whole-pipeline switch between API models and small models

**Status:** Accepted
**Date:** 2026-12-08

### Context

The agent must run on API models (Gemini now; OpenAI or Anthropic later) and on small
open-weight models (SLMs) served by the team. The owner wants to compare the two by running
the **whole pipeline** on one or the other, not mixing them. Cost per call matters for the
5 lakh calls/day roadmap. No provider contract may be invented (CLAUDE.md).

### Decision

1. **One interface, few adapters.** The orchestrator talks only to the `LLM` interface
   (`agent/llm.py`).
   - `OpenAICompatibleLLM` speaks the OpenAI Chat Completions tool-calling contract. It
     serves OpenAI, Gemini (through Google's documented OpenAI-compatibility layer, beta),
     and self-hosted servers (vLLM, Ollama, llama.cpp).
   - `AnthropicLLM` speaks the Anthropic Messages contract.
   - Both are built from contract notes in `docs/integrations/`.
2. **`BRAIN` selects the whole pipeline:**
   - `BRAIN=llm` uses `LLM_PROVIDER` (`gemini` | `openai` | `anthropic`) with its key and
     `LLM_MODEL`.
   - `BRAIN=slm` uses `SLM_BASE_URL`, `SLM_MODEL` and `SLM_API_KEY` (an OpenAI-compatible
     server).
   - There is no live fallback between the two, so each run is a clean measurement.
   - With no brain configured, the app uses `NullLLM`: every turn gets the controlled
     fallback.
3. **Portable tool schemas.** Schemas are simplified (references inlined, optional types
   flattened) before they are sent. The backend still validates the full strict models.
4. **Policy updates ride inside tool results**, never as mid-conversation system messages,
   which not every provider accepts.
5. **Gemini as grader, not as checker.** Conversation quality in the scenario suite (M9) is
   graded offline by an API model. It is never in the live call path.
6. **SLM hosting for prototype tests:** a Kaggle GPU notebook behind a Cloudflare quick
   tunnel (`docs/integrations/slm-kaggle.md`). It is not used for the live demo.

### Consequences

**Positive**
- Switching provider or brain is configuration only.
- Business rules, tools and tests are untouched by the choice of model.
- SLM and LLM runs are directly comparable on pass rate, latency and cost.

**Negative**
- The Gemini compatibility layer is beta, and its tool-result round trip is not documented
  verbatim. A live smoke test must confirm it before relying on it.
- Small models are weaker at tool selection and Hinglish. Expect more refusals and
  fallbacks; the backend keeps them safe.
- The quick tunnel's URL changes every session, and it has no uptime guarantee.

### Amendment (2026-12-09): Claude Code headless mode as a test brain

- **Added:** `LLM_PROVIDER=claude_code` runs each model step through the local `claude -p`
  CLI with the owner's own login (`ClaudeCodeLLM`, `docs/integrations/claude-code.md`). It is
  for the owner's testing on their own machine, so the agent can be exercised before an API
  key is bought.
- **Limits:**
  - Not for the demo or production. Anthropic's terms point products and services to API key
    authentication, and a deployed agent uses `AnthropicLLM`.
  - It works only on the host, never in the Docker image.
  - It is too slow for voice.
- **Unchanged:**
  - Claude Code gets no tools of its own and only chooses the next step. The backend runs
    every tool (ADR-001).
  - The `LLM` interface, the tools and the business rules are unchanged.

### Amendment (2026-12-09): AICredits gateway as an API provider

- **Added:** `LLM_PROVIDER=aicredits` reaches Claude, and other models, through AICredits, a
  prepaid INR gateway (`docs/integrations/aicredits.md`).
  - It uses the existing `OpenAICompatibleLLM` against `https://api.aicredits.in/v1`.
  - The key is `AICREDITS_API_KEY`.
  - No new adapter is needed.
- **Why the OpenAI format** (at first): the gateway's Messages endpoint documents Bearer auth
  only, and it documents no way to turn off Claude Haiku 5.5's default thinking.
- **Changed the same day:** `aicredits` now uses `AnthropicLLM` on `/v1/messages`, with Bearer
  auth, thinking off and prompt caching.
  - Measured: the Chat Completions endpoint cached nothing; the Messages endpoint cached the
    tools and fixed policy, and accepted `thinking: {"type": "disabled"}`.
  - On 6 scenarios: 75% cheaper and 41% faster. Any quality effect is not yet measured.
  - Settings `LLM_THINKING` and `LLM_PROMPT_CACHE` apply to both Anthropic-format providers.
- **Limits:**
  - Prompts pass through a third party and are kept for 7 days. That is fine for the
    synthetic-data prototype. A deployment with real retailer data needs Anthropic's own API,
    or a reviewed data agreement.
  - The gateway's `models` fallback array is never sent, so each run measures one model.

------------------------------------------------------------------------

## ADR-020: Sarvam for streaming speech-to-text and text-to-speech

**Status:** Accepted
**Date:** 2026-12-08

### Context

ADR-012 named Sarvam as the candidate STT/TTS provider, subject to a proof of concept.
ADR-017 asks for WebSocket streaming. ADR-013 needs barge-in. The workbook has 10 retailer
languages. Spike S2 read Sarvam's docs and measured the service live
(`docs/integrations/sarvam.md`, `scripts/probe_sarvam.py`).

### Decision

1. **STT:** Sarvam realtime streaming WebSocket, `saaras:v4`, server VAD endpointing.
   Start from `stream_type=fast` and `silence_duration_ms` between 500 and 700, tuned in M11.
2. **TTS:** Sarvam streaming WebSocket, `bulbul:v4-flash`, one customer or conversational
   persona per language (listed in the contract note). Output in the transport's own format
   (16 kHz PCM for the browser, 8 kHz for telephony), so the gateway does not resample.
3. **Barge-in:** `vad.speech_start` from STT triggers it. Sarvam has no TTS cancel message,
   so the gateway stops playback, closes the TTS socket and switches to a spare socket that
   is already open and configured.
4. **Languages:** nine retailer languages plus English are served end to end. Assamese is
   understood by STT but cannot be spoken by TTS, so Assamese retailers are offered Hindi or
   English (owner decision, plan D-8). Odia uses `or-IN` for STT and `od-IN` for TTS; the
   adapter maps it.
5. Sarvam sits behind `STTAdapter` and `TTSAdapter` (NFR-42), so another provider can be
   added later, for example for Assamese, without touching the gateway.

### Consequences

**Positive**
- Measured speech overhead is about 0.95 s per turn (STT final about 0.75 s, TTS first audio
  about 0.2 s), leaving most of the 2.5 s budget to the LLM and tools.
- Clean round trips matched 0.99 to 1.00 in all 10 languages, at 16 kHz and 8 kHz.
- One vendor for both directions, with Indian-language voices.
- Cost is about ₹2 per 1,000 characters of agent speech plus ₹0.49 per minute of retailer
  audio: roughly ₹3.9 for a 3-minute call before the LLM and telephony.

**Negative**
- No per-word or per-utterance confidence in realtime STT. CS18 reprompting relies on the
  backend's own checks and the confirmation read-back.
- No TTS cancel message: barge-in depends on closing sockets, and a spare socket must be
  kept warm (the socket closes after 60 s without messages, so it needs a ping).
- Silence is billed, and the retailer's audio streams for the whole call.
- Tamil has no customer or conversational v4-flash persona; Malayalam and Odia use a Hindi
  persona. Voice quality there needs the owner's listening check.
- The measured accuracy used synthetic speech. Accuracy on real, noisy retailer speech is
  measured in M11.

------------------------------------------------------------------------
## Open items after acceptance

All ADRs above are accepted. These implementation-level items remain
open and are tracked in `docs/implementation/implementation-plan.md`
§7:

- [x] Prototype calling mode: browser first, then Exotel (architecture §7).
- [x] Selected STT/TTS provider and measured Hindi performance: Sarvam (ADR-020), measured in spike S2.
- [x] Whether the provider supports immediate playback stop and generation cancellation: no cancel message; closing the TTS socket stops it (measured 36–57 ms). See ADR-020.
- [x] Unit/box/carton conversion source: none in the workbook; the agent clarifies with the retailer (ADR-007).
- [ ] Exact order schema and submission destination for the distributor system.
- [x] Callback scheduling fields: a date+time field (FR-14 open-question answer).
- [x] Consent/DND and recording/retention requirements beyond `Do_Not_Call_Flag`.
- [ ] Whether Redis is needed in the first iteration.
- [ ] Whether a queue is needed immediately or only for campaign simulation.
- [ ] Definition and workload assumptions behind 500,000 calls/day.
- [x] Dynamic language detection and switching during calls (ADR-015).
- [x] Voice transport: WebRTC for the browser, Exotel WebSocket for phone, one Voice Gateway (ADR-017).
- [x] LiveKit vs Pipecat for browser WebRTC (ADR-017; plan D-16, spike S4): Pipecat (ADR-017 amendment, 2026-12-08).
- [x] Angry/abusive retailer handling: sentiment tracking with backend-enforced de-escalation (ADR-018).
- [ ] Sentiment thresholds (calm turns to step down, interruption rate) and lexicon coverage beyond Hindi/Hinglish/English (ADR-018).
- [x] Whether the STT provider exposes acoustic emotion signals (ADR-018; spike S2): no. Realtime STT returns text, language and VAD events only, so sentiment stays text-based.
- [x] Model strategy: provider-agnostic interface, whole-pipeline `BRAIN=llm|slm` switch (ADR-019).
- [x] Live confirmation of the Gemini compatibility layer's tool-result round trip (ADR-019; confirmed 2026-12-08, needs thought signatures echoed back, see docs/integrations/openai-compatible.md).
- [ ] SLM choice by measurement under `BRAIN=slm` (ADR-019; M9).

------------------------------------------------------------------------

## ADR-021: Demo deployment on a single server with a password-protected HTTPS proxy

**Status:** Proposed (2026-12-13)

### Context

The demo has to be reachable over the internet. Browser voice (ADR-017) needs HTTPS for the
microphone and a TURN relay on an open UDP port, which managed web platforms generally do not
offer. The application has no authentication of its own, and every call costs money at the
speech and model providers. The target server is small, and building the image needs more
memory than running it.

### Decision

- One virtual machine runs the same containers as development: the app, PostgreSQL and coturn,
  plus Caddy (`docker-compose.prod.yml`). The monolith is unchanged (ADR-010).
- The image is built on a developer machine and pulled from a private registry.
- Caddy terminates HTTPS and requires a password on everything except `/healthz` and the
  telephony webhooks, which the app verifies itself.
- The database publishes no port and is on a network the TURN relay cannot reach. Only the
  relay's listening port is published; relayed media reaches the app over the compose network.

### Consequences

**Positive** - The deployment matches what is tested locally. - No code change is needed. -
The demo is not open to anyone who finds the link.

**Negative** - One server: no redundancy or backups. - One shared password, not user accounts
or roles. - The shared-password proxy is not the authentication a production system needs.

------------------------------------------------------------------------

## ADR-022: Record a complaint against an earlier order without changing its record

**Status:** Accepted (2026-12-13)

### Context

A complaint about an earlier order was escalated to a person at once, with only a free-text
summary. The owner wants the agent to look the order up, ask what was wrong and register it.
`orders.record` is the structured order the retailer confirmed and the distributor received
(ADR-005, ADR-016). Writing a claimed correction into it would destroy that evidence.

### Decision

-   A complaint is its own row, `order_complaints`, owned by the orders module: the order (none
    for an order from the purchase history), issue type, per product the ordered quantity (from
    the backend) and the received and expected quantities (the retailer's claim), a neutral
    description and a status (`OPEN`).
-   The earlier order gets `complaint_status = DISPUTED`. Its `record`, value and stock are not
    changed; no replacement or refund is created. A person resolves it: registering a complaint
    also creates a `PREVIOUS_ORDER_COMPLAINT` escalation.
-   The tool `register_order_complaint` needs a confirmed identity, accepts only the retailer's
    own orders and products in them, and the call goes on afterwards. The model cannot escalate
    a complaint that is not registered (`REGISTER_COMPLAINT_FIRST`).

### Consequences

**Positive** - What was ordered stays provable. - A person gets structured facts instead of a
sentence. - The retailer can still order on the same call.

**Negative** - Resolving complaints (closing them, credit notes, replacements) is not built.
- The retailer's claim is recorded as said; nothing verifies it against delivery data.

