"""Who may be called, and in what order (FR-01, NFR-33, plan M7).

Pure functions. The service gathers the facts (DND flag, attempts, today's calls, window)
and asks here. Do-not-call is never overridable.
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from app.recommendations.engine import overdue_ratio
from app.recommendations.schemas import RecommendationConfig
from app.retailers.schemas import RetailerContext


class Ineligible(StrEnum):
    DO_NOT_CALL = "DO_NOT_CALL"
    MAX_ATTEMPTS_REACHED = "MAX_ATTEMPTS_REACHED"
    ALREADY_CALLED_TODAY = "ALREADY_CALLED_TODAY"
    OUTSIDE_CALLING_WINDOW = "OUTSIDE_CALLING_WINDOW"


@dataclass(frozen=True)
class EligibilityFacts:
    do_not_call: bool
    attempts_made: int
    called_today: bool
    in_window: bool
    window_override: bool = False  # operator choice, logged; never covers DND


def ineligible_reasons(
    facts: EligibilityFacts, max_attempts: int, *, check_window: bool
) -> list[Ineligible]:
    """Empty list means the retailer may be called now."""
    reasons: list[Ineligible] = []
    if facts.do_not_call:
        reasons.append(Ineligible.DO_NOT_CALL)
    if facts.attempts_made >= max_attempts:
        reasons.append(Ineligible.MAX_ATTEMPTS_REACHED)
    if facts.called_today:
        reasons.append(Ineligible.ALREADY_CALLED_TODAY)
    if check_window and not facts.in_window and not facts.window_override:
        reasons.append(Ineligible.OUTSIDE_CALLING_WINDOW)
    return reasons


@dataclass(frozen=True)
class Priority:
    overdue: Decimal  # highest SKU overdue ratio (plan M7: "highest SKU due_ratio")
    retailer_due: bool  # days since their most recent order >= purchase frequency

    def sort_key(self) -> tuple:
        return (not self.retailer_due, -self.overdue)


def call_priority(context: RetailerContext, config: RecommendationConfig) -> Priority:
    ratios = [r for r in (overdue_ratio(h, config) for h in context.purchase_history) if r]
    recent = [
        h.days_since_last_order for h in context.purchase_history if h.days_since_last_order >= 0
    ]
    most_recent = min(recent) if recent else None
    return Priority(
        overdue=max(ratios, default=Decimal(0)),
        retailer_due=most_recent is not None
        and most_recent >= context.preferences.purchase_frequency_days,
    )
