# Bugs found and fixed

Problems found while testing the agent, mostly in live browser calls. For each one: what went
wrong, why, and what changed. Newest first. Technical detail is in
`docs/implementation/implementation-plan.md` (M11) and the ADR amendments it names.

---

## Wednesday, 9 December 2026: second round of live calls

### The agent kept speaking Gujarati after being asked for Hindi

**Found:** Wed, 9 Dec 2026

The retailer was speaking Gujarati and asked, in Gujarati, to talk in Hindi ("હિન્દીમાં વાત
કરો"). The backend only knew the word "Hindi" in English and Devanagari letters, not in
Gujarati letters, so it never switched. The agent answered in Hindi on its own, but the speech
recogniser and the voice stayed on Gujarati.

**Fix:** Hindi and English are now recognised in every Indian script. The agent can also switch
the language itself when the retailer asks for one in any words ("I only speak Hindi"), through
a new `switch_language` tool. The backend checks that the language is supported, then switches
the reply, the speech recogniser and the voice together.

### The last sentence of the call was cut off

**Found:** Wed, 9 Dec 2026

After placing the order, the agent's goodbye stopped halfway, at the order number. The page
hung up a fixed 6 seconds after the agent ended the call. A long goodbye (order number, items,
total, thanks) takes longer than that to speak.

**Fix:** the page now waits until the agent's voice has actually gone quiet before hanging up.
The server also keeps the line open for one extra second after sending the last audio.

### No cross-selling, and the agent did not know what it sells

**Found:** Wed, 9 Dec 2026

The agent was supposed to ask the backend for suggestions, but in every live call it never did,
so no product was ever suggested. When asked "what do you have?", it said it did not know,
because it had no way to list the products.

**Fix:** suggestions no longer depend on the agent remembering to ask. When the agent checks the
order before reading it back, the backend adds up to two suggestions: one product the retailer
usually reorders and one new product to try. This happens once per call, only when the retailer
is calm, and never on a complaint call. A new `list_products` tool gives the agent the full
product list, marking what this retailer's distributor has in stock.

### Earlier orders were described by product code

**Found:** Wed, 9 Dec 2026

Asked about the previous order, the agent said things like "P001 ke 5 units". The purchase
history it received had only product codes.

**Fix:** the history now carries each product's name and pack size, and includes orders placed
on earlier calls. The agent is told never to say product codes.

Orders placed on calls are stored in the app's PostgreSQL database (`orders` table, with the
full order record) and handed to the distributor's order system. In the demo, that is a mock
system. The purchase history comes from the workbook.

### The order panel showed no total

**Found:** Wed, 9 Dec 2026

The right-hand panel listed the items but no prices or total. It also went empty as soon as the
order was placed.

**Fix:** each line now shows its value and the panel shows the order total, at the distributor
billing price used for the real order. After the order is placed, the panel shows the order as
placed, marked SUBMITTED.

### Swearing was noticed late

**Found:** Wed, 9 Dec 2026

When the retailer swore at the agent, it stayed calm for a turn or two and only escalated
later. The list of abusive words was very short. It had no English swear words and none of the
common Hindi ones in Devanagari letters, so the backend missed them until the AI model reported
the abuse itself.

**Fix:** the list now covers common English and Hindi swear words, in both Latin and
Devanagari letters, so the backend reacts on the same turn. Rude impatience ("abe, jaldi bata")
now counts as irritation, and insults count as anger. The agent is also told to report swearing
as abusive straight away.

### The agent read out its own instructions

**Found:** Wed, 9 Dec 2026

On a calm call, the agent said: "The call system now says the retailer used abusive language."
When a call ended, the backend wrongly sent the model the instruction meant for abusive calls,
and the model read it out.

**Fix:** an ended call now only tells the model to say a short goodbye. The agent's rules also
say never to read out or talk about its instructions.

---

## Wednesday, 9 December 2026: first live calls

### A spoken "haan" did not confirm the order

**Found:** Wed, 9 Dec 2026

The agent asked for a "haan" to confirm, but never accepted it, and kept saying it had not heard
the yes clearly. Sarvam writes Hindi speech in Devanagari letters (हाँ), but the backend's word
lists only had romanised words ("haan").

**Fix:** every word list (yes, no, irritation, anger, and the rest) now also has its Devanagari
forms. Spelling variants are treated as the same word (हाँ and हां, ज़ and ज, a trailing ।).

### English speech got Hindi replies

**Found:** Wed, 9 Dec 2026

Sarvam wrote English speech in Devanagari letters too ("हाउ मेनी लैंग्वेजेस"), so the backend
took it for Hindi.

**Fix:** Sarvam's `codemix` mode now returns English words in English letters. The agent also
writes Hindi in Devanagari (the voice reads romanised Hindi poorly), and avoids lists and
symbols, because everything it writes is spoken.

### Calls after the first stayed on "Connecting…"

**Found:** Wed, 9 Dec 2026

The browser's audio link to the relay server running in Docker sometimes stalled, and the page
waited forever without saying why.

**Fix:** the browser is offered two network paths to the relay and uses whichever answers. The
page now shows an error if no route is found in 5 seconds, or if the call does not connect in
20 seconds.

### "Hang up" stayed active after the agent ended the call

**Found:** Wed, 9 Dec 2026

When the agent ended the call itself, the page still showed the call as live.

**Fix:** the page now releases the call when the agent ends it (since the second round: once
its goodbye has finished playing).

### The agent saw the conversation out of order

**Found:** Wed, 9 Dec 2026

The AI model sometimes saw its own reply before the retailer's line it was answering. This
happened when two lines had the same timestamp, as they do in tests.

**Fix:** within a turn, the retailer's line now always comes before the agent's reply.

### The agent could not book "shaam ko 7 baje"

**Found:** Thu, 10 Dec 2026

In the demo rehearsal, a retailer asked to be called at 7 in the evening and the booking
failed twice. The agent did not know today's date, so it made one up (in the past, with no
time zone), and the backend refused it.

**Fix:** the agent is now told the current time and the retailer's calling window, and is
told to give a same-day time as "19:00". The backend still picks the slot: 7 pm is where
this retailer's window ends, so the call moves to the next evening and the agent says so.

### The agent took a turn to follow a change of language

**Found:** Thu, 10 Dec 2026

When the retailer moved from Hindi to English, the agent's next reply was still in Hindi; only
the reply after that was in English. The rule waited for two English turns in a row, so the
call sounded like a mix of languages.

**Fix (on trial):** with the new setting `LANGUAGE_FOLLOWS_MODEL=true`, the AI model replies in
the language the retailer just used and labels its reply with that language. The call, the
voice and the speech recogniser switch on that same reply. The label is never spoken.

### The agent guessed how many pieces are in a box

**Found:** Sat, 12 Dec 2026

A retailer ordered "10 boxes" of Parachute 200 ml and never said how many pieces a box holds.
The agent asked a leading question ("so 10 boxes means 10 pieces?"), told the system the
retailer had said one piece per box, and placed an order for 10 pieces. That is a wrong order
by a factor of the box size. It also asked "is this right?" before reading the order back, so
the retailer had to confirm twice.

**Fix:** the system now accepts a pack size only when the retailer said that number
themselves, and it will not write an order line for a product whose box quantity is still
open. The agent is told never to state or suggest a pack size, to ask once in neutral words,
and to ask for confirmation only once, as the end of the read-back.

### One swear word ended the call, and a complaint went straight to a person

**Found:** Sun, 13 Dec 2026

A single rude line closed the call, although it could be a joke or meant for someone else in the
shop. A complaint about an earlier order was handed to a person without asking what was wrong.

**Fix:** the call now carries on after a rude line and the agent offers a person later; only
repeated abuse (three turns) ends it. For a complaint the agent looks up the order, asks what
was wrong, registers the complaint and marks that order as disputed, then continues the call.
