"""Guardrails enforced in code, not only in the prompt (plan M8, ADR-001, FR-13, NFR-09).

- The agent may not say an order is placed unless submit_order returned SUBMITTED in this
  turn. Otherwise the reply is replaced by a safe one.
- A reply may not mention the sentiment tracking (FR-19).
- A reply that is empty or only whitespace is replaced.
"""

import re
from dataclasses import dataclass

SAFE_NOT_PLACED = (
    "Abhi order final nahi hua hai. Main poori list padh kar sunata hoon, "
    "aur aapki haan ke baad hi order bhejunga."
)
SAFE_EMPTY = (
    "Maaf kijiye, main abhi theek se jawab nahi de paaya. Kya aap ek baar phir bata sakte hain?"
)

_PLACED_CLAIM = re.compile(
    r"\b(order)\b.{0,40}\b(placed|submitted|confirmed|captured|book|booked|successfully|"
    r"ho gaya|ho gya|ho gayi|save|done|complete|completed|place ho|bhej diya|bhej diya gaya)\b"
    r"|\b(successfully)\b.{0,30}\b(order|captured|placed)\b"
    r"|\border\s+(ho\s+gaya|place\s+ho\s+gaya|submit\s+ho\s+gaya)\b",
    re.IGNORECASE,
)
_SENTIMENT_LEAK = re.compile(
    r"\b(sentiment|emotion|mood|anger level|irritation level)\b", re.IGNORECASE
)


@dataclass(frozen=True)
class GuardResult:
    text: str
    replaced: bool
    reason: str | None = None


def check_reply(text: str, *, submitted_this_turn: bool) -> GuardResult:
    if not text or not text.strip():
        return GuardResult(SAFE_EMPTY, True, "EMPTY_REPLY")
    if _SENTIMENT_LEAK.search(text):
        return GuardResult(SAFE_EMPTY, True, "SENTIMENT_LEAK")
    if not submitted_this_turn and _PLACED_CLAIM.search(text):
        return GuardResult(SAFE_NOT_PLACED, True, "ORDER_CLAIM_WITHOUT_SUBMISSION")
    return GuardResult(text.strip(), False)
