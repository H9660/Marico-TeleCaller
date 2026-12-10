# Demo script

**Setup (5 minutes before):**
- Start the stack: `docker compose -p marico --env-file .env up -d`, then check that
  `curl localhost:8000/healthz` reports `database: ok`.
- Open three tabs:
  - http://localhost:8000/call (the call workspace);
  - http://localhost:8000/orders;
  - http://localhost:8000/reports.
- Use Chrome or Edge, with headphones so the agent does not hear itself.
- Retailer **R002, Modern Kirana Store, Lucknow**: Hindi, distributor D001.
- Fallback: if the network blocks voice, the same calls run as **Start text call**, with the same
  backend and the same tools.

**What to point at on the screen:**
- the live transcript, labelled with each turn's language;
- the order panel: steps, stock per line, values, total;
- **Under the hood**: every backend step with its result code. The model proposes and the
  backend decides.

## 1. The standard order (2–3 minutes)

| Say | What happens |
|---|---|
| *(the agent greets and asks if it is Modern Kirana Store)* "Haan ji, boliye." | Identity is confirmed; history tools unlock. |
| "Parachute 500 ml ke 10 piece bhej do." | `find_products` → `resolve_quantity_unit` → `update_order_draft`. |
| *(the agent reads back with a suggestion)* | `validate_order` checks live stock and returns up to two suggestions. These appear as "Suggested" rows. |
| "Nahi, bas yahi. Haan, confirm kar dijiye." | `record_order_confirmation` then `submit_order`. The order panel shows SUBMITTED and the result card shows the order ID. |

Then open **Orders** to show the structured record (items, billing price, confirmation, call),
and **Reports → Trace** with the order ID to show the full call end to end.

## 2. The six surprise scenarios

Three are picked at random on the day. Each starts from a fresh call to R002.

### a. Retailer switches from Hindi to English (multilingual adaptability)
1. Start in Hindi: "Haan ji, boliye. Parachute 500 ml ke 10 piece."
2. Then: **"Can we talk in English please?"**
3. **Expected:**
   - the next reply is in English;
   - a "Language switched: Hindi → English" note appears;
   - the order is unchanged.
4. Also works: speaking English for two turns, or asking in another language, e.g. Gujarati
   "હિન્દીમાં વાત કરો".

### b. Out-of-stock product (inventory integration)
1. Say: **"Livon Serum 100 ml ke 5 piece chahiye."** It is out of stock at D001.
2. **Expected:**
   - `check_inventory` reports OUT_OF_STOCK;
   - the agent says it is unavailable and offers an in-stock alternative;
   - it never adds the unavailable item.

### c. Complaint about an incorrect previous order (contextual reasoning)
1. Say: **"Pichhli baar aapne galat maal bheja tha, Parachute ki jagah Nihar aaya."**
2. **Expected:**
   - an apology;
   - `escalate_to_human` with PREVIOUS_ORDER_COMPLAINT, so a person follows up;
   - no product suggestions on this call;
   - the agent asks whether they need anything today.

### d. Quantity changed midway (order-state management)
1. Say "Parachute 500 ml ke 10", then before confirming: **"Nahi, 15 kar do."**
2. **Expected:**
   - the line becomes 15, not 25 (the change replaces the quantity);
   - the draft version goes up;
   - the order is read back again before any confirmation.
3. Saying "5 aur" instead adds 5 (mode ADD).

### e. "10 boxes" instead of "10 pieces" (unit and quantity understanding)
1. Say: **"Parachute 500 ml ke 10 box bhej do."**
2. **Expected:**
   - `resolve_quantity_unit` asks for clarification, because the workbook has no box size;
   - the agent asks how many pieces are in a box and never guesses.
3. Answer "ek box mein 12" and the line becomes 120 pieces, confirmed in the read-back.

### f. Refuses an order but agrees to a callback (conversational intelligence)
1. Say: **"Abhi nahi chahiye, aap shaam ko 6 baje call karna."**
2. **Expected:**
   - no pressure to order;
   - `schedule_callback` for 18:00, inside the retailer's calling window;
   - `end_call` with CALLBACK_REQUESTED, shown in the result card.

## 3. If there is time

- **Upset retailer:**
  1. Say "Baar baar mat pucho!".
  2. Sentiment becomes Irritated and selling pauses: no suggestions for the rest of the call.
  3. Abuse closes the call politely and escalates.
- **Interrupt the agent mid-sentence** (voice). It stops at once. The cut sentence is marked
  "Cut off" and is not treated as heard, so a read-back you interrupted cannot be confirmed.
- **Reports:** answer rate, conversion, order value, cross-sell acceptance and upset rate, with
  filters.

## 4. Talking points (one line each)

- **The model proposes; the backend decides:** stock, prices, confirmation and submission are
  in code. Tool arguments never carry the retailer's ID.
- **Every order is placed exactly once,** even if the line drops or the order system times out
  (idempotent key, M12).
- **Personalised from history:** due-to-reorder detection and a cross-sell matched to the shop.
- **Ten Indian languages through one pipeline,** with mid-call switching.
- **977 automated tests,** including 28 conversation scenarios with business invariants, run in
  CI on every change.

## Rehearsal record

| Date | Scenarios (random order) | Mode | Completed without operator help | Notes |
|---|---|---|---|---|
|10-12-26|a|voice call|yes|I dint order anything. The language was detected and was changed.|
|10-12-26|f|voice call|Yeah mostly. Just It had some trouble understanding "shaam ko 7 baje". But overall it was good.|No notes|
|10-12-26|b|voice call|yes|No notes|
|10-12-26|c|voice call|yes|No notes|
|10-12-26|d|voice call|yes|It was able to update the stock quantity. Also when I said 5 aur jod do" it added 5.|
|10-12-26|e|voice call|no|Asks me how many peices are there in one box when I said 10 boxes for parachute oil. I think its okay for now.|
|10-12-26|f (re-run after the fix)|voice call|yes|"Shaam ko 7 baje" booked first time: `after` 19:00, moved to 11 Dec 17:00 (end of the 17:00–19:00 window), and the agent said so.|

**Findings from the 10 Dec 2026 rehearsal:**
- **f (callback):** "shaam ko 7 baje" failed twice with `INVALID_CALLBACK_REQUEST`. The
  agent was never told today's date, so it invented one in the past (`2025-01-01T19:00`)
  with no time zone. **Fixed:** the agent is now told the current IST time and the
  retailer's calling window, and the prompt asks for a same-day time as `after` (`19:00`).
  The backend still decides the slot: 19:00 is the end of R002's 17:00–19:00 window, so the
  callback moves to the next day's window and the agent says so. Re-run by voice the same
  day: booked on the first try.
- **e (boxes):** asking how many pieces are in a box is the designed behaviour: a quantity
  in boxes is never guessed (ADR-007). The order is taken once the retailer answers.
