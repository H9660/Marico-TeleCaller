# C. Business logic: how the agent decides

The language model holds the conversation. Every business decision below is made in backend code,
and the model can only ask for it through a tool (ADR-001). The same rules therefore apply on
every call, can be tested, and are not changed by how a retailer phrases something. Each rule
names the file it comes from.

## 1. When to call a retailer

**Who is eligible.** A retailer is called only if all of these hold
(`campaigns/eligibility.py`, `campaigns/config.py`):

| Rule | Value | Overridable |
|---|---|---|
| Not marked do-not-call (workbook flag, or asked during a call) | always checked | **Never**, even by an operator |
| Fewer than the maximum attempts | 3 (`MAX_CALL_ATTEMPTS`) | config |
| Not already called today | one call a day | no |
| Inside the retailer's preferred calling window (workbook) | checked when dialling | an operator may override a campaign, and it is logged |

**Who goes first.** Eligible retailers are queued by need (`call_priority`):
1. retailers who are **due**: days since their last order ≥ their usual purchase frequency;
2. within that, the retailer with the **most overdue product** (highest overdue ratio, see 2).

**Retries.** An unanswered or failed call is retried 2 hours later (`retry_backoff`), up to the
attempt cap. A callback the retailer asked for is booked at the time they chose. It does not count
toward the cap, because it is not cold outreach.

## 2. What products to recommend

Recommendations come from a deterministic engine (`recommendations/engine.py`, ADR-006). It works
from the retailer's own purchase history and their distributor's live stock.

**Replenishment: what they are due to reorder.** For each product the retailer has bought:
- expected cycle = 30 × last order quantity ÷ average monthly quantity (in days);
- overdue ratio = days since last order ÷ expected cycle;
- the product is **due** when the ratio is **≥ 0.8** (`due_ratio_threshold`);
- due products are ranked by most overdue, then the retailer's preferred brands, then volume.

**Only what can be delivered.** A product is suggested only if the retailer's own distributor
holds at least one minimum-order quantity (`orderable_units`).
- If a due product is out of stock, the first in-stock **substitute** from the mapping is offered
  instead (for example, another pack of the same oil).
- This is the "asks for an out-of-stock product" case.

**On the call.** The backend attaches up to two suggestions (one replenishment, one cross-sell)
to the first order read-back (`agent/tools.py: _may_suggest`, ADR-006 amendment). It does so
only when:
- the retailer is identified;
- the retailer is calm;
- selling is not paused;
- there is no complaint on the call.

The model only words the suggestion.

## 3. How much to recommend

Suggested quantity = **max(minimum order quantity, average monthly quantity × purchase frequency
in days ÷ 30)**, rounded, then **capped at the distributor's available stock**
(`_suggested_quantity`).

The quantity is a prompt for discussion, never an order. Nothing reaches the order unless the
retailer says it.

**Whatever the retailer asks for is checked** (`units/`, `orders/service.py`):
- **Colloquial quantities and units:**
  - number words in Hindi, English and Hinglish ("das", "dozen");
  - spoken units such as "piece", "packet", "litre";
  - pack sizes ("500 ml") resolved against the catalogue.
- **Undefined units:** "boxes", "cartons" and "dabba" have no conversion in the workbook. The
  agent asks how many pieces are in one and never guesses (ADR-007). A number the retailer gives
  applies to that call only.
- **Stock and order rules:** no line may exceed the distributor's available stock or go below
  the minimum order quantity.
- **Changes:** a change replaces the quantity rather than adding to it, unless the retailer says
  "more". The order must then be read back and confirmed again (ADR-004).

## 4. When to cross-sell

Cross-sell and upsell candidates come from two sources (`recommendations/cross_sell_map.json`):
- **The workbook's cross-sell opportunity for the retailer** (5 opportunity types).
- **12 basket rules.** Example: a retailer buying a heart-healthy Saffola oil is offered Saffola
  Oats.

A cross-sell is offered only when every condition holds:
- **At most one per call** (plan A-7), across the whole conversation.
- **Not to an upset retailer:**
  - once the retailer is irritated, angry or abusive, selling is paused for the rest of the
    call (ADR-018), and the backend refuses the suggestion tool;
  - suggestions already on the table are recorded as declined.
- **Cooldown:** not on the next call to a retailer who was upset by a suggestion last time
  (FR-19).
- **Not when the workbook says "No clear opportunity".**
- **Not on a complaint call.**
- **Not after two refusals:** a product refused twice counts as irritation, and selling pauses.

## 5. When to escalate to a human

A person is alerted through an escalation record with a neutral summary (no abusive words are
stored). The call then closes politely.

| Trigger | How it is detected | Reason code |
|---|---|---|
| The retailer asks for a person | the model calls `escalate_to_human` | `HUMAN_REQUESTED` |
| Complaint about an earlier order | the model records it; then takes any new order | `PREVIOUS_ORDER_COMPLAINT` |
| Abusive language | backend word list (Hindi, English, Devanagari) or the model's report; selling stops at once | `ABUSIVE_LANGUAGE` |
| A request the agent cannot handle (discounts, credit, delivery promises) | the policy forbids promising them | `UNSUPPORTED_REQUEST` |
| Quantity still unclear after 3 attempts | backend counter | `REPEATED_CLARIFICATION_FAILURE` |
| 3 backend failures in a row | backend counter | `TOOL_FAILURE` |
| The AI model fails on 3 turns in a row | backend counter; the call closes in the retailer's language | `PROVIDER_FAILURE` |
| A confirmed order the order system never acknowledged | retried with the same key; a person checks it went once | `ORDER_SUBMISSION_PENDING` |

**Not escalated:**
- An angry, but not abusive, retailer gets one apology, then the options: finish only what they
  asked for, a callback, or a person.
- A retailer who is busy gets a callback at the time they choose (`schedule_callback`).

## 6. Rules that hold on every call

- **Identity first:** nothing about the shop's history is mentioned until the retailer has
  confirmed who they are (plan A-5).
- **Explicit confirmation:** an order is placed only after a full read-back and a clear, calm
  "yes" to that exact version.
  - An annoyed "haan haan" is not a yes.
  - A yes given while upset is not a yes.
  - Any change after the yes needs a new read-back (ADR-004, ADR-005).
- **Prices:** order values use the distributor billing price; MRP is reference only (FR-12).
- **One order, once:** each submission carries a key made from the draft version, so a retry
  never places a second order (ADR-005, M12).

These rules are checked in the scenario suite: 28 conversations, run in CI, with invariants on
stock, confirmation, prices and privacy (`tests/scenarios`).
