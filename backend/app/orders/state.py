"""Order draft state machine (ADR-004 with the C-8 defaults). The only place transitions exist.

ADR-004 edges are listed as written. Additions from the plan (C-7/C-8), plus one flagged below:
- EMPTY -> CANCELLED: an abandoned empty draft when the call drops (C-7).
- FAILED -> DRAFT: after a stock change at submission the agent builds a new draft
  version, which needs a new read-back (C-8).
- FAILED -> CANCELLED: a failed draft is closed when the call drops.
- CONFIRMED -> DRAFT: ADR-004's prose says "any subsequent change requires revalidation and
  a new read-back", but its diagram shows no such edge. The prose is followed, so the retailer
  can change their mind after a yes and before submission. Submission still needs a confirmed
  draft at the same version, so an unconfirmed change can never ship. Flagged for review.
"""

from enum import StrEnum

from app.core.errors import AppError


class DraftStatus(StrEnum):
    EMPTY = "EMPTY"
    DRAFT = "DRAFT"
    VALIDATING = "VALIDATING"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    CONFIRMED = "CONFIRMED"
    SUBMITTED = "SUBMITTED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


_E = DraftStatus

TRANSITIONS: dict[DraftStatus, frozenset[DraftStatus]] = {
    _E.EMPTY: frozenset({_E.DRAFT, _E.CANCELLED}),  # + CANCELLED (C-7)
    _E.DRAFT: frozenset({_E.DRAFT, _E.VALIDATING, _E.CANCELLED}),
    _E.VALIDATING: frozenset({_E.DRAFT, _E.AWAITING_CONFIRMATION}),
    _E.AWAITING_CONFIRMATION: frozenset({_E.DRAFT, _E.CONFIRMED, _E.CANCELLED}),
    _E.CONFIRMED: frozenset({_E.SUBMITTED, _E.FAILED, _E.DRAFT}),  # + DRAFT (see docstring)
    _E.FAILED: frozenset({_E.DRAFT, _E.CANCELLED}),  # + DRAFT, CANCELLED (C-8)
    _E.SUBMITTED: frozenset(),
    _E.CANCELLED: frozenset(),
}


def can_transition(source: DraftStatus | str, target: DraftStatus | str) -> bool:
    return DraftStatus(target) in TRANSITIONS[DraftStatus(source)]


def assert_transition(source: DraftStatus | str, target: DraftStatus | str) -> None:
    if not can_transition(source, target):
        raise AppError(
            "INVALID_TRANSITION",
            f"The order cannot move from {DraftStatus(source).value} to "
            f"{DraftStatus(target).value} in its current state.",
            http_status=409,
            details={"from": DraftStatus(source).value, "to": DraftStatus(target).value},
        )
