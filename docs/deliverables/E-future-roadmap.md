# E. Future roadmap: from prototype to production for Marico

What the prototype already has:
- a working voice agent in the browser, with the phone path built;
- a deterministic business core: stock, confirmation, idempotent orders;
- reliability handling for disconnects, model failures and an order system that does not
  answer;
- reports and call traces;
- 977 automated tests run in CI on every change.

What production needs, grouped by owner and in rough order.

## 1. Integrations (needs Marico and distributor input)

| Item | Why | Open decision |
|---|---|---|
| Real distributor OMS: schema, transport, acknowledgements, delivery date | The prototype sends a canonical order record to a mock adapter. The real system must also accept a repeated key without placing the order twice (ADR-005 amendment). | D-3 |
| Live inventory, with reservation at confirmation | The workbook stock is a snapshot. Production needs live stock and a short reservation between "yes" and submission. | D-12, D-15 |
| Box and carton conversions per SKU | "10 boxes" is clarified with the retailer today, because the workbook has no conversions (ADR-007). A master table removes the question. | C-1, D-2 |
| Pricing rules | Can the agent quote the billing price, or only MRP? Schemes and discounts are out of scope and escalated today. | D-9 |
| CRM and sales-team handoff | Escalations and callbacks become tickets in the sales team's existing tool, with live transfer where telephony allows. | — |

## 2. Telephony and voice

- **Carrier telephony:**
  - a carrier for Indian numbers with consented test lines first, then campaign traffic;
  - DND registry checks;
  - signed webhooks.
  - The Twilio and Exotel transports are built (M13). Their live call is pending an upgraded
    account or Exotel's AgentStream.
- **Latency below 2.5 s** (measured 2.84 s p50, `docs/implementation/m11-latency-baseline.md`):
  - speak a short acknowledgement while tools run;
  - fold validation into order updates to save a model step;
  - use a faster or smaller model for routine turns (the `BRAIN=slm` switch exists);
  - re-measure with the same query.
- **Speech capacity:** enterprise limits for several thousand concurrent streams, and a second
  provider behind the existing adapter for resilience and for Assamese speech output (D-8).

## 3. Compliance, consent and data

- **Consent and recording:** consent capture, a recording policy (today only text transcripts
  are kept, never audio; storing them is an app-start option, on for the demo), and retention
  and deletion schedules (D-10, NFR-31).
- **Real retailer data:** phone numbers live in a secrets store; the database keeps only
  synthetic contact IDs.
  - This is already enforced: numbers are never stored or logged (D-13, NFR-32).
  - Access control, audit logs and data-residency confirmation are still needed.
- **Security:** authentication on the operator pages and APIs (today they are an open demo), a
  secrets manager, and dependency and penetration reviews.

## 4. Scale and operations

- **Infrastructure:**
  - managed queue (Redis Streams, SQS or Kafka) split by region and language;
  - horizontal voice gateways;
  - managed PostgreSQL;
  - one deployable remains the default; a module is extracted only when measured load needs
    it (ADR-010).
- **Observability:**
  - metrics and traces exist (M14);
  - still needed: dashboards and alerts on answer rate, latency, model and speech error rates,
    submission failures, and escalations waiting.
- **Capacity:** the plan in B §4, re-run with pilot measurements (answer rate, call length,
  conversion).

## 5. Agent quality

- **Native-speaker review** of the word lists (yes, no, abuse, language names) and fallback
  replies for every language. Only Hindi and English are reviewed today.
- **Evaluation:**
  - the scenario suite (28 conversations, invariants in CI) runs nightly against the live
    model;
  - live runs scored 76% at the last baseline;
  - the weak scenarios are listed in the plan.
- **Calibration from data:** sentiment thresholds, the overdue threshold (0.8) and the
  suggested-quantity formula, tuned on pilot outcomes (ADR-018 open item).
- **Recommendations:** move from rules to a learned ranker only once the suggestion log has
  enough accepted and declined outcomes. Keep the stock and safety rules in code.

## 6. Rollout plan

1. **Shadow:** the agent listens to human calls and proposes, without speaking.
2. **Pilot:** one region, 1–2 languages, a matched control group of human telecallers, 6–8
   weeks.
3. **Expand** by region and language once conversion, order value and complaint rates match or
   beat the control (B §5).
