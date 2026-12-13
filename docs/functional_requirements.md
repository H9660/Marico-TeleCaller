# Functional Requirements --- Marico AI General Trade Telecalling Agent

**Status:** Draft for review\
**Version:** 0.1\
**Scope:** Functional behaviour of the prototype and the intended
production direction.

## 1. Purpose

Build an AI-powered outbound telecalling agent that can engage General
Trade retailers in a natural conversation, understand replenishment
needs, recommend relevant Marico products, capture and validate an
order, obtain explicit confirmation, and produce a structured order
record.

The agent should behave like a helpful sales representative rather than
a conventional IVR.

## 2. Users and actors

  -----------------------------------------------------------------------
  Actor                               Description
  ----------------------------------- -----------------------------------
  Retailer                            General Trade outlet contacted by
                                      the agent

  Campaign operator                   Configures or initiates a calling
                                      campaign and reviews outcomes

  AI voice agent                      Conducts the conversation and
                                      proposes business actions

  Backend services                    Retrieve data, validate business
                                      rules, and execute authorised
                                      operations

  Human representative                Handles escalations, complaints, or
                                      cases the agent cannot resolve

  Distributor/order system            Source of distributor inventory and
                                      destination for accepted orders
  -----------------------------------------------------------------------

## 3. Functional requirements

### FR-01 --- Outbound call initiation

-   The system shall select eligible retailers from a campaign/calling
    queue.
-   The system shall use the retailer-to-distributor mapping in
    `Retailer_Master`.
-   The system shall respect the retailer's preferred calling window and
    `Do_Not_Call` flag where those fields are present.
-   The system shall associate each call attempt with a
    backend-generated call/session ID and retailer ID.
-   The prototype may simulate outbound calling through a browser
    interface; the production design shall support an approved telephony
    provider. I plan to use Exotel to place real call from the agent to the retailer. More
    about it can be found here: https://exotel.com/pricing/enterprise-contact-center/
-   Real calls shall use approved, consent-based arrangements and
    synthetic contact details for the challenge.

### FR-02 --- Retailer identification and context

-   The system shall identify the retailer using the backend
    call-session mapping, not a retailer-supplied browser/session value.
-   Before or immediately after call connection, the backend shall
    retrieve relevant retailer profile, distributor mapping,
    preferences, and purchase history.
-   The agent shall greet the retailer using available, appropriate
    context.
-   If identity or context cannot be established confidently, the agent
    shall avoid making retailer-specific claims and shall clarify or
    escalate.

### FR-03 --- Language adaptation

-   The agent shall communicate in the retailer's preferred language
    when supported.
-   The agent shall handle language switching during a call, including
    Hindi-to-English switching as specified in the challenge.
-   The agent shall use simple, conversational language appropriate for
    a retailer with limited technical expertise.
-   If speech recognition or language confidence is insufficient, the
    agent shall ask the retailer to repeat or clarify rather than
    inventing meaning.

### FR-04 --- Conversation and turn management

-   The system shall support two-way, streaming voice interaction.
-   The system shall detect speech, silence, and turn completion using
    appropriate audio processing/turn-detection capabilities.
-   The agent shall support interruption (barge-in): stop current speech
    playback, cancel generation where supported, preserve committed
    business state, and process the new utterance.
-   The system shall maintain conversation state for the active call.
-   The agent shall not treat partial or interrupted speech as a
    completed business instruction without adequate interpretation.

### FR-05 --- Retailer inventory and replenishment discovery

-   The agent shall ask about current stock or replenishment needs when
    relevant.
-   If the requirement is not clear from the retailer the agent should 
    ask and not `assume` the stock.
-   The agent may use purchase history to identify likely replenishment
    opportunities.
-   Historical purchases shall be treated as context and recommendation
    evidence, not proof of current physical stock.
-   The agent shall ask clarifying questions when current stock,
    product, pack size, or requested quantity is unclear.

### FR-06 --- Product discovery and product information

-   The agent shall retrieve product details from `Product_Master` or
    the product catalogue service.
-   The agent shall answer supported questions about product, brand,
    category, pack size, MRP, and distributor billing price, subject to
    the applicable business rules.
-   The agent shall distinguish MRP from
    `Distributor_Billing_Price_INR`; the latter shall be used for
    illustrative order-value calculations as specified in the challenge.
-   The agent shall not invent product details or prices when the
    catalogue does not contain the required information.

### FR-07 --- Personalised recommendations (ADR-006)

-   The system shall use available purchase history and retailer
    preferences to identify relevant products.
-   The recommendation logic shall consider historical
    quantity/frequency, days since last order, and other retailer_preferences
    from the `Retailer_preferences` table.
-   The system shall check distributor-specific inventory before
    presenting an item as orderable.
-   Recommendations shall be explainable in simple terms (for example, a
    product the retailer regularly purchases or a relevant complementary
    product).
-   The agent shall not pressure the retailer or present a
    recommendation as a requirement.
-   The initial prototype should use deterministic, testable business
    rules; the LLM may verbalise recommendations but shall not be the
    sole authority for recommendation eligibility or quantity.

### FR-08 --- Cross-sell and upsell

-   The agent shall identify relevant cross-sell/upsell opportunities
    from available preferences and purchase patterns.
-   The agent shall make a limited, relevant suggestion at an
    appropriate point in the conversation.
-   The retailer shall be free to decline without blocking the primary
    order flow.
-   The system shall record whether a suggestion was accepted or
    declined for evaluation. Again we should follow `ADR-008` here to check inventory status before recommending anything.
-   For reference we have a cross-sell-opportunity table in the `Retailer-Preferences` table.
-   If the retailer shows irritation or anger at any point, including in
    reaction to a suggestion, the agent shall drop the suggestion
    immediately, shall not repeat or rephrase it, and shall make no
    further suggestions for the rest of the call (FR-19, ADR-018).

### FR-09 --- Quantity and unit understanding (ADR-007)

-   The agent shall extract product/SKU, quantity, and selling unit from
    natural language.
-   The system shall support explicit units such as pieces and litres
    where the catalogue supports them.
-   The system shall handle colloquial expressions such as "box",
    "carton", "peti", "same as last time", and ask for clarification
    when the mapping is unavailable or ambiguous.
-   Unit conversion shall use an explicit, SKU-specific pack/unit
    mapping. The system shall not assume that all boxes or cartons
    contain the same number of pieces.
-   The supplied workbook has no box/carton/case/peti conversions. For
    such units the agent shall ask the retailer for the quantity in the
    SKU's `Selling_Unit`. If the retailer states the pack content, the
    backend computes the total, and the agent reads it back in selling
    units before adding it (ADR-007).
-   The canonical order representation shall store SKU, numeric
    quantity, selling unit, and resolved pack/size.
-   The agent shall confirm ambiguous quantities before adding them to
    the order draft.

### FR-10 --- Distributor inventory validation

-   The system shall identify the correct distributor using the
    retailer-to-distributor mapping.
-   The system shall check `Available_Stock_Units` before accepting a
    requested quantity.
-   The system shall not accept a quantity greater than the available
    stock snapshot supplied for the challenge.
-   The system shall revalidate stock at order confirmation/submission
    time where the integration permits.
-   If inventory is insufficient or stale, the agent shall explain the
    constraint and ask whether the retailer wants an available quantity,
    an alternative, or no item.
-   Production integration should support atomic reservation/allocation
    or an equivalent inventory-safe operation where available.

### FR-11 --- Order draft management (ADR-004 state machine)

-   The system shall maintain an authoritative order draft in the
    backend for each call/order.
-   The retailer shall be able to add items, remove items, and change
    quantities during the conversation.
-   Updating a quantity shall replace the previous quantity for that
    line unless the retailer explicitly asks to add more.
-   The system shall maintain a clear association between the draft,
    retailer, distributor, call session, and SKU lines.
-   The LLM may propose draft mutations, but the backend shall validate
    and apply them.

### FR-12 --- Order validation and value calculation

-   The system shall validate SKU existence, pack size/unit, positive
    quantity, distributor mapping, inventory constraints, and available
    price information.
-   The system shall calculate illustrative order value using
    `Distributor_Billing_Price_INR`, not MRP.
-   The system shall return validation errors in a form the agent can
    explain and resolve.
-   The system shall not submit an invalid order.

### FR-13 --- Explicit order confirmation and submission

-   Before submission, the agent shall read back the complete order,
    including product/pack and quantity, and request explicit
    confirmation.
-   A confirmation shall apply only to the exact version of the order
    draft read back to the retailer.
-   If the retailer changes any line after read-back, the order shall be
    revalidated and read back again before submission.
-   The backend shall submit only an explicitly confirmed, valid order.
-   The system shall generate a structured order record containing at
    least retailer ID, distributor ID, SKU, quantity, order value, and
    confirmation status.
-   The system shall prevent duplicate submissions on retries through
    idempotency protection.
-   The agent shall report success only after the backend confirms
    successful submission.

### FR-14 --- Callback handling

-   The agent shall recognise a callback request or a refusal
    accompanied by willingness to speak later.
-   The system shall capture the requested callback time/window when
    available.
-   The system shall schedule a callback task and record the outcome.
-   If the retailer does not specify a time, the agent shall ask for a
    suitable time or use an explicitly configured policy; it shall not
    invent a commitment.

### FR-15 --- Complaint and human escalation

-   The agent shall recognise complaints, incorrect previous-order
    claims, unsupported requests, and cases requiring human judgement.
-   The agent shall avoid arguing with the retailer or making
    unsupported promises.
-   The system shall create an escalation record with retailer ID, call
    ID, reason, and relevant conversation summary.
-   The agent shall tell the retailer what will happen next, based on
    the actual escalation result.
-   Human escalation shall be available as a controlled backend
    operation.
-   For a complaint about an earlier order, the agent shall not hand the
    call to a person at once. It shall look up the earlier order, ask the
    retailer what was wrong (product, quantity received and expected),
    register a complaint, mark the order as disputed without changing its
    record, create a follow-up escalation, and continue the call (ADR-022).
-   Anger that persists after a de-escalation attempt, repeated abusive
    language, or anger caused by a complaint shall lead the agent to offer
    a human representative and, if the retailer accepts or the abuse keeps
    coming, to create an escalation (FR-19).

### FR-16 --- Call outcome and persistence

-   The system shall persist call metadata, status, timestamps, outcome,
    and relevant structured events.
-   The system shall persist order drafts and submitted orders
    separately from conversational transcript data.
-   Transcripts/recordings, if collected, shall be subject to defined
    access and retention policies.
-   The system shall record key outcomes such as answered, unanswered,
    callback requested, order submitted, no order, complaint, and
    escalated.
-   The system shall record retailer sentiment changes as structured call
    events (level, signal source, conversation phase, timestamp). It shall
    flag calls where the retailer became upset, without storing abusive
    text in logs (FR-19).

### FR-17 --- Scenario-driven testing (ADR - 002)

-   The system shall use `Call_Scenarios` as a test-case source, not as
    a collection of executable tools.
-   The `Call_Scenarios` sheet in the workbook is the ground truth: 19
    scenarios, `CS01`–`CS19`. It takes precedence over the "20
    scenarios" stated in the challenge PDF and the workbook README.
-   The sheet gives only setup, expected behaviour and pass criteria.
    The test fixtures supply the remaining fields below (retailer,
    utterances, expected tool calls, final state), using real workbook
    IDs.
-   Each scenario shall define initial data, retailer utterances or
    interaction conditions, expected agent behaviour, expected tool
    calls, and expected final state.
-   Project-authored scenarios supplement the sheet for behaviours it
    does not cover. They use the `EX` prefix (e.g. `EX01`) so they can
    never collide with workbook IDs, and they are kept in a versioned
    file in the repository. The supplied workbook is never edited.
-   Workbook and project scenarios are stored together in the
    `call_scenarios` database table with a `source` of `WORKBOOK` or
    `PROJECT`, as a test catalogue. The runtime agent never reads it
    (ADR-002).
-   The prototype shall test at least normal ordering, ambiguity, stock
    constraints, language switching, complaints, callbacks, order
    quantity changes, unit ambiguity, and an angry or abusive retailer,
    including anger during a cross-sell (`EX01`–`EX03`).
-   The implementation shall support repeatable tests using the
    synthetic dataset.

### FR-18 --- Campaign and operational reporting

-   The system shall expose campaign and call outcomes for review.
-   The system should report answer rate, order conversion, average
    order value, average SKUs/order, cross-sell acceptance, escalation
    rate, call duration, and order submission failures.
-   The system should report the share of calls where the retailer
    became upset, and how often that happened right after a suggestion.
    This tells us when cross-selling is hurting the relationship.
-   The system should support filtering outcomes by campaign, retailer
    segment, language, and distributor where data is available.

### FR-19 --- Retailer sentiment detection and de-escalation (ADR-018)

-   The system shall track the retailer's sentiment on every turn of the
    call, at one of four levels: `CALM`, `IRRITATED`, `ANGRY`,
    `ABUSIVE`.
-   Detection shall combine fast deterministic signals with the
    language model's judgement (ADR-018):
    -   Deterministic signals: anger and abuse phrases in Hindi, Hinglish
        and English (extensible per language), repeated refusal of the
        same suggestion, and repeated interruptions of the agent.
    -   The model's judgement, reported through a bounded tool.
-   Sentiment can rise on a single turn. It falls back only after a
    configured number of consecutive calm turns.
-   The backend, not just the prompt, shall enforce these effects:
    -   **`IRRITATED` or worse:** all selling pauses for the rest of the
        call. Recommendations, cross-sell and upsell are refused, and any
        suggestion on the table is recorded as declined. The agent
        acknowledges the feeling briefly, keeps its replies short, and
        returns to what the retailer wants.
    -   **`ANGRY`:** the agent apologises once, calmly and without
        arguing or blaming, then offers clear options: finish only the
        order they asked for, a callback at a time they choose, or a
        human representative. If anger persists after this attempt, or
        it stems from a complaint, the agent offers escalation.
    -   **`ABUSIVE`:** the agent stays polite, never mirrors the
        language and carries on with the call: a rude line may be banter or
        meant for someone else. Before the call ends it offers a person once.
        Only when the abuse keeps coming (three abusive turns) does it stop
        all sales activity, record an escalation and close the call politely
        (ADR-018 amendment).
-   Sentiment shall never change committed order state. Lines already in
    the draft stay as they are unless the retailer changes them.
-   An angry or sarcastic "yes" ("haan haan, jo karna hai karo") is not an
    explicit confirmation. The agent shall read back the order and obtain
    a clear yes before submission (FR-13).
-   If the retailer asks not to be called again, the do-not-call
    flow applies (CS16).
-   If the retailer became upset because of a suggestion, the
    recommendation service shall skip cross-sell and upsell for that
    retailer for a configured number of later calls
    (`CROSS_SELL_COOLDOWN_CALLS`, default 1).
-   The agent shall not tell the retailer that their sentiment is being
    tracked or labelled.

## 4. Core business rules

1.  `Retailer_Master` determines the retailer-to-distributor mapping.
2.  Distributor inventory must be checked against the retailer's mapped
    distributor.
3.  `Available_Stock_Units` is a snapshot; the agent must not accept a
    quantity greater than the supplied available stock.
4.  `Distributor_Billing_Price_INR` is used for illustrative order-value
    calculations; MRP is reference information.
5.  Purchase history is a signal for personalisation/replenishment, not
    a guarantee of current stock at the retailer.
6.  A scenario is a test of system behaviour; a tool represents a
    bounded business operation.
7.  Only the backend can validate and submit an order.
8.  Explicit confirmation is required before order submission.
9.  A changed order must be confirmed again.
10. No unsupported product, stock, price, delivery, or order-status
    claim may be fabricated.

## 5. Out of scope for the initial prototype

-   Real commercial-scale calling to actual retailers. I have planned it later with exotel.
-   Integration with live Marico/distributor systems unless access is
    explicitly provided.
-   Production-grade inventory reservation if the supplied dataset is
    only a static snapshot.
-   Fully autonomous dispute resolution.
-   Advanced ML recommendation training; deterministic rules are
    sufficient for the first prototype.
-   Long-term semantic memory/vector search unless a demonstrated
    requirement emerges.

## 6. Open questions for review

-   What exact callback scheduling fields and policies are available?
A:  For now you can assume that we have a date,time field for callback only. 
-   Does the supplied workbook contain a SKU-specific case/box
    conversion mapping? If not, where should it come from?
A:  No. `Selling_Unit` holds only the base unit (piece, 1-litre pack,
    5-litre pack, sachet); there is no box/carton conversion. The agent
    clarifies the quantity with the retailer (see FR-09, ADR-007).
-   Is there an explicit consent/DND policy field beyond the supplied
    `Do_Not_Call` flag?
A:  No.
-   What is the required order submission schema of the target
    distributor system?
A: 
