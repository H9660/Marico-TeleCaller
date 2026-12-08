"""Exhaustive transition test (plan M5 acceptance). The expected edges are written out here,
independently of the implementation, so the table cannot drift unnoticed."""

import pytest

from app.core.errors import AppError
from app.orders.state import DraftStatus as S
from app.orders.state import assert_transition, can_transition

# ADR-004 edges (11), plus the four additions: C-7/C-8 (three) and CONFIRMED -> DRAFT (see
# app/orders/state.py).
EXPECTED = {
    (S.EMPTY, S.DRAFT),
    (S.DRAFT, S.DRAFT),
    (S.DRAFT, S.VALIDATING),
    (S.VALIDATING, S.DRAFT),
    (S.VALIDATING, S.AWAITING_CONFIRMATION),
    (S.AWAITING_CONFIRMATION, S.DRAFT),
    (S.AWAITING_CONFIRMATION, S.CONFIRMED),
    (S.CONFIRMED, S.SUBMITTED),
    (S.CONFIRMED, S.FAILED),
    (S.DRAFT, S.CANCELLED),
    (S.AWAITING_CONFIRMATION, S.CANCELLED),
    # additions
    (S.EMPTY, S.CANCELLED),
    (S.FAILED, S.DRAFT),
    (S.FAILED, S.CANCELLED),
    (S.CONFIRMED, S.DRAFT),
}


def test_every_pair_of_states_matches_the_expected_edges():
    for source in S:
        for target in S:
            assert can_transition(source, target) == ((source, target) in EXPECTED), (
                source,
                target,
            )


def test_changing_a_confirmed_draft_goes_back_to_draft_and_needs_a_new_yes():
    assert can_transition(S.CONFIRMED, S.DRAFT)
    assert not can_transition(S.CONFIRMED, S.CANCELLED)  # a confirmed order is submitted or fails


def test_submitted_and_cancelled_are_terminal():
    for source in (S.SUBMITTED, S.CANCELLED):
        assert all(not can_transition(source, t) for t in S)


def test_rejected_transition_raises_stable_code():
    with pytest.raises(AppError) as exc:
        assert_transition(S.DRAFT, S.CONFIRMED)  # must be read back first
    assert exc.value.code == "INVALID_TRANSITION"
    assert exc.value.http_status == 409
    assert exc.value.details == {"from": "DRAFT", "to": "CONFIRMED"}


def test_accepts_plain_strings_as_stored_in_the_database():
    assert can_transition("AWAITING_CONFIRMATION", "CONFIRMED")
    assert not can_transition("CONFIRMED", "CANCELLED")
