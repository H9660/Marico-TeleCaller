# Non-Functional Requirements --- Marico AI General Trade Telecalling Agent

**Status:** Draft for review\
**Version:** 0.1

## 1. Purpose

This document defines quality attributes and operational constraints for
the AI telecalling prototype and the proposed production direction.
Values not specified by the challenge are marked **TBD** and should be
agreed after measuring the prototype.

## 2. Latency and responsiveness

-   **NFR-01:** The voice experience shall support streaming input and
    output; it should not wait for the entire conversation or response
    to complete before processing/playing available chunks.
-   **NFR-02:** The system shall measure end-of-user-turn to first
    audible agent response, tool execution time, STT latency, LLM
    time-to-first-token/audio, TTS time-to-first-audio, and network time
    separately.
-   **NFR-03:** The prototype shall establish a measured latency
    baseline before setting a hard service-level target.
-   **NFR-04:** The system should retrieve retailer context early and in
    parallel with call setup where possible.
-   **NFR-05:** The system shall cancel obsolete generation and stop
    queued playback when a barge-in is detected, subject to provider
    capabilities.
-   **NFR-06:** The system should avoid unnecessary sequential backend
    calls; independent reads may execute concurrently.

## 3. Conversation quality

-   **NFR-07:** Speech recognition and speech generation should support
    the languages selected for the prototype, including the retailer's
    preferred language where supported.
-   **NFR-08:** The agent should use concise, natural, respectful
    language suitable for Indian General Trade retailers and avoid
    technical jargon.
-   **NFR-09:** The agent shall ask a clarification question rather than
    guessing when product, quantity, unit, language, or intent
    confidence is insufficient.
-   **NFR-10:** The agent shall not speak over the retailer after a
    detected interruption.
-   **NFR-11:** The agent should make recommendations sparingly and
    relevantly; declining a recommendation must not degrade the service.
-   **NFR-48:** When the retailer is irritated or angry, the agent shall
    stay calm, brief and respectful. It shall never argue, blame, use
    sarcasm, or mirror abusive language, and its next reply shall
    acknowledge the retailer before anything else (FR-19, ADR-018).
-   **NFR-49:** Sentiment detection shall not add a sequential model call
    to a turn. Deterministic signals run on the final transcript in
    milliseconds, and the model's judgement arrives within the same turn
    through a tool call.
-   **NFR-50:** Sentiment labels are derived personal data. Logs and
    events shall store the level, signal type and phase, but never the
    abusive words themselves. Sentiment shall not be used to rank or
    penalise retailers beyond the cross-sell cooldown in FR-19.

## 4. Reliability and correctness

-   **NFR-12:** Business-critical operations (order draft mutation,
    validation, confirmation, submission, callback scheduling,
    escalation) shall be executed by backend services with explicit
    contracts.
-   **NFR-13:** Order submission shall be idempotent so network retries
    do not create duplicate orders.
-   **NFR-14:** The order service shall enforce valid state transitions
    and reject submission from invalid states.
-   **NFR-15:** The system shall distinguish transient failures from
    business-rule failures and return actionable error codes.
-   **NFR-16:** The system shall not report order success until the
    order service returns a successful submission result.
-   **NFR-17:** The system shall tolerate a voice-provider disconnect
    without corrupting persisted order state. Also if the retailer cuts the call and there is no
    sufficient data present then it should not be persisted in the DB. For example the retailer
    says "I want Saffola oil 5..." and then call cut. Now 5 could mean "5 litre bottle"
    or 5 bottles of 1 Litre. So in this case no order confirmation should be done.
-   **NFR-18:** The system shall revalidate inventory near submission;
    where atomic reservation is unavailable, the limitation shall be
    explicit.

## 5. Scalability and capacity

-   **NFR-19:** The architecture shall have a scale-out path for the
    challenge's stated target of 500,000 outlets called in a day.
-   **NFR-20:** Campaign scheduling, call initiation, call processing,
    and analytics shall be independently scalable where justified.
-   **NFR-21:** The system shall enforce provider-aware call concurrency
    and rate limits.
-   **NFR-22:** The live audio/media path shall avoid unnecessary
    durable-event-bus hops; asynchronous campaign events and analytics
    may use a queue/event bus.
-   **NFR-23:** Capacity planning shall account for average call
    duration, answer rate, retry policy, peak calling windows, provider
    limits, and model concurrency.
-   **NFR-24:** Production capacity targets (calls/day, peak concurrent
    calls, audio bandwidth, model throughput, queue lag) shall be
    validated through load testing.

## 6. Security, privacy, and compliance

-   **NFR-25:** Retailer identity and call-session association shall be
    established by trusted backend state.
-   **NFR-26:** The LLM shall not receive unrestricted credentials or
    direct database access.
-   **NFR-27:** All tool calls shall be authenticated, authorised,
    validated, and logged by backend services.
-   **NFR-28:** Secrets and provider credentials shall be stored in a
    secrets manager or protected environment configuration, never in
    source control.
-   **NFR-29:** Data in transit shall use secure transport; sensitive
    data at rest shall use appropriate encryption in production.
-   **NFR-30:** Access to retailer records, call metadata, transcripts,
    and recordings shall be role-controlled.
-   **NFR-31:** Recording/transcript collection, retention, deletion,
    and consent requirements shall be defined before production use.
-   **NFR-32:** Real outbound calling shall only occur through an
    approved, consent-based setup. The challenge explicitly requires
    simulated or approved consent-based calling and synthetic contact
    details.
-   **NFR-33:** Do-not-call and calling-window restrictions shall be
    enforced by the backend before call initiation.

## 7. Observability and auditability (Should not hinder performance)

-   **NFR-34:** Each campaign, call, session, order draft, and order
    submission shall have correlation identifiers.
-   **NFR-35:** The system shall log state transitions, tool calls,
    validation outcomes, provider errors, and order submission outcomes.
-   **NFR-36:** Logs shall avoid unnecessary sensitive personal data and
    secrets.
-   **NFR-37:** The system should expose metrics for call attempts,
    answer rate, call duration, latency, interruptions, tool failures,
    order conversion, escalation, and cost per successful order.
-   **NFR-38:** A trace shall make it possible to follow a call from
    campaign selection through voice interaction and order submission.

## 8. Maintainability and testability

-   **NFR-39:** Business rules shall be implemented in testable
    services, separate from LLM prompts.
-   **NFR-40:** API schemas and order-state transitions shall be
    documented and versioned.
-   **NFR-41:** The system shall support deterministic tests using the
    supplied synthetic dataset and `Call_Scenarios`.
-   **NFR-42:** Voice-provider and model integrations shall be behind
    adapters so providers can be replaced without rewriting business
    logic.
-   **NFR-43:** Architectural decisions and material trade-offs shall be
    recorded in ADRs.

## 9. Availability and recovery

-   **NFR-44:** The prototype shall handle provider/API timeouts and
    return a controlled conversational fallback.
-   **NFR-45:** Campaign jobs shall be durable so a process restart does
    not silently lose scheduled work.
-   **NFR-46:** Call/session state shall distinguish transient in-memory
    state from persisted business state.
-   **NFR-47:** Recovery behaviour for interrupted calls, duplicate
    provider webhooks, and partial order submission shall be tested.


## 10. Initial measurable targets --- proposed, not contractual

  -----------------------------------------------------------------------
  Metric                              Initial target
  ----------------------------------- -----------------------------------
  First audible response latency      Measure baseline first; proposed
                                      target under 2.5 seconds for common
                                      turns

  Barge-in stop latency               Measure baseline; target under 500
                                      ms where provider stack permits

  Order correctness                   100% of submitted test orders match
                                      the explicitly confirmed draft

  Duplicate order submissions         0 in idempotency/retry tests

  Inventory rule violations           0 in supplied-data test suite

  Scenario test coverage              All supplied `Call_Scenarios`
                                      represented in automated tests

  Selling after detected anger        0 suggestions made after the
                                      retailer is `IRRITATED` or worse,
                                      across all scenario tests

  API availability                    Initially use Gemini API for the app (Update: Later on I used Claude Haiku 5.5 on the output via AICredits.in).

  Scale target                        Design and capacity plan for
                                      500,000 call attempts/day; validate
                                      with load tests
  -----------------------------------------------------------------------

These are engineering targets proposed, not values
mandated by the case study. Voice latency depends on network, STT,
model, tools, and TTS, and should be measured end-to-end.
