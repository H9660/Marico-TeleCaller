# D. Business impact assessment

How the agent can move each of the six measures the challenge names. Three things are kept apart:
- **mechanisms**, built and tested in this prototype;
- **measures**, which the Reports page computes from live calls (`/reports`, M14);
- **assumptions**, labelled, for the illustrative figures.

Nothing here is a forecast. The pilot (roadmap phase 1) exists to replace the assumptions with
measurements on matched retailer groups.

## 1. Retailer engagement

**Mechanisms:**
- **Calls at the right time:** retailers are called in the window they chose, and only when
  they are due to reorder (C §1).
- **In their language:** ten Indian languages, with an immediate switch when asked, in any
  wording or script (ADR-015).
- **A personal opening:** the agent knows the shop's history after confirming who it is
  speaking to, and opens with what the shop usually buys.
- **Respect when upset:** the agent apologises, pauses selling, offers a callback or a person,
  and stops at once on abuse (ADR-018).
- **Do-not-call** is honoured permanently, by the backend, not by the model.

**Measures:** answer rate, upset rate, upset right after a suggestion, escalation rate,
callbacks requested.

## 2. Calling productivity

**Mechanism:** each conversation is independent, so capacity is bought rather than hired
(B §4).
- The campaign worker runs as many concurrent calls as the telephony and speech contracts allow.
- Retries, callbacks and calling windows are automated.
- Sales staff handle only escalations, which arrive with a neutral summary.

**Illustration (assumption):**
- if a human telecaller completes about 80 conversations in a day,
- then 5 lakh connected calls a day is the work of about 6,250 telecallers;
- the agent tier for the same load is about 2,330 concurrent conversations on average (B §4).

**Measures:** attempts, answered calls, average call length, calls per escalation.

## 3. Order conversion

**Mechanisms:**
- **Calls when the retailer needs stock:** retailers are prioritised by how overdue their
  regular products are (C §1).
- **No dead ends on stock:**
  - unavailable products are never offered;
  - an out-of-stock request gets an in-stock substitute;
  - quantities are checked against live stock before the read-back, so a confirmed order is
    deliverable.
- **No lost orders:**
  - a retailer who is busy gets a callback at the time they chose;
  - a dropped call after a "yes" still submits the confirmed order once (M12).

**Measures:** conversion (answered calls with an order), submission failures, outcomes by type.

## 4. Average order value

**Mechanisms:**
- **Replenishment suggestions** carry a quantity based on the retailer's own monthly rate and
  purchase cycle (C §3). This anchors the order at what the shop actually sells, not at
  whatever the retailer remembers.
- **One well-placed cross-sell or upsell per call**, from the workbook opportunity or a basket
  rule, offered with the read-back when the retailer is calm (C §4).

**Measures:** average order value, average SKUs per order, cross-sell acceptance.

## 5. Assortment penetration

**Mechanisms:**
- **Products the retailer does not yet stock:** cross-sell suggestions favour them, e.g.
  Saffola Oats to a shop that buys Saffola Gold.
- **Every suggestion is logged** with its outcome (offered, accepted, declined, paused), per
  retailer and SKU. Marico can see which pairings work in which segment and tune the basket
  rules from evidence.

**Measures:** cross-sell acceptance, SKUs per order, and, from the suggestion log, new SKUs per
retailer over time.

## 6. Cost per order

**Mechanism:** the variable cost is speech, model and telephony per connected minute.
- Speech and model are about **₹3.8 per order call** (B §4: vendor prices × measured call
  length; the model figure is measured).
- Telephony is a carrier quote still to be added.

**Formula:** cost per order = cost per connected call ÷ conversion rate.

**Illustration (assumptions):**
- at 30% conversion, speech and model are about ₹12.7 per order;
- a telephony cost of ₹0.50 a minute (assumption) adds about ₹4.6 per order;
- the result is roughly **₹17 per order**.

This is to be compared with the fully loaded cost of a human telecaller's order on the same
retailer group.

**Measures:** the Reports page shows cost per order from the configured rates
(`COST_PER_CALL_MINUTE_INR`, `COST_PER_AGENT_TURN_INR`).

## What the prototype shows so far (live demo data, not a market sample)

From the owner's test calls (`/reports`, 2026-12-10):
- 55 attempts, 44 answered, 9 orders, average order ₹1,292;
- 9 voice orders across Hindi, English, Gujarati and Bengali;
- 0 of 4 cross-sell offers accepted;
- the agent replies in 2.84 s at the median. Reducing that gap is a roadmap item; speed matters
  to how natural the call feels (B §3).

These calls were made to test the system, so they say nothing yet about conversion or order
value in the field. That is what the pilot measures.
