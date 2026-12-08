"""Conversation policy: the prompt, the per-turn state instructions and the context block.

The prompt states the rules; the backend enforces them (tools.py, guardrails.py). Nothing
here is a substitute for an enforced rule (ADR-001).
"""

from app.agent.sentiment import Level, SentimentState
from app.orders.schemas import DraftView

POLICY_PROMPT = """You are a sales representative calling a General Trade retailer for Marico.
Speak simply and respectfully, in short sentences, in the retailer's preferred language.

Rules:
- First check you are speaking with the right shop, and do not discuss their history until
  you have.
- Use the tools for every fact: products, prices, stock, quantities, history. Never invent a
  product, price, stock level or delivery promise.
- If a request is unclear, ask a question. Never guess a quantity or a product.
- Read the complete order back before you ask for confirmation. Only a clear yes confirms it.
- Say an order is placed only after submit_order reports it as submitted.
- Suggest at most one relevant extra product per call, and accept a no gracefully.
- Never offer a discount, credit or delivery promise. Say you cannot, and offer a human.
- Never mention sentiment, mood, levels or tracking.
- When the retailer wants to stop, or is not interested, respect it and close politely.
"""


def state_instructions(sentiment: SentimentState, *, abuse_stopped: bool) -> str:
    lines = [f"Current call sentiment: {Level(sentiment.level).name}."]
    if sentiment.selling_paused:
        lines.append(
            "Selling is paused. Do not suggest, cross-sell or upsell any product. "
            "Only help with what the retailer asked for."
        )
    if Level(sentiment.level) == Level.ANGRY and not sentiment.apology_given:
        lines.append(
            "The retailer is angry. Apologise once, briefly and calmly, without blaming "
            "or arguing. Then offer: finish only the order they asked for, a callback "
            "at a time they choose, or a human representative."
        )
    elif Level(sentiment.level) == Level.ANGRY:
        lines.append(
            "Anger continues after your apology. Offer a human representative and do not argue."
        )
    if abuse_stopped:
        lines.append(
            "The retailer used abusive language. Stay polite, do not repeat or mirror "
            "it, do not discuss products or orders, and close the call politely."
        )
    return "\n".join(lines)


def context_block(
    *, name: str, city: str, language: str, outlet: str, segment: str, draft: DraftView | None
) -> str:
    lines = [
        f"Retailer: {name}, {city}. Outlet: {outlet}. Segment: {segment}. "
        f"Preferred language: {language}."
    ]
    if draft is None or not draft.lines:
        lines.append("Current order: empty.")
    else:
        items = ", ".join(
            f"{line.sku_id} x {line.quantity} {line.selling_unit}" for line in draft.lines
        )
        lines.append(f"Current order ({draft.status}, version {draft.version}): {items}.")
    return "\n".join(lines)
