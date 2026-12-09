"""M12: dropped calls, an order system that does not answer and a failing model, injected with
fake adapters. After every failure the scenario invariants of M9 still hold."""

import pytest
from sqlalchemy import select

from app.agent.llm import FakeLLM, LLMError, LLMTimeout
from app.agent.models import Conversation
from app.agent.orchestrator import (
    ESCALATE_AFTER_FALLBACKS,
    TECHNICAL_GOODBYES,
    end_on_disconnect,
)
from app.campaigns import service as campaigns
from app.core.errors import AppError
from app.followups.models import Escalation
from app.orders import service as orders
from app.orders.adapters import OMSUnavailable
from app.orders.models import Confirmation, Order, OrderDraft
from tests.agent.conftest import reply, tool
from tests.agent.test_turns import ORDER_LINE, _confirm_identity, _open, _turn
from tests.campaigns.helpers import live_session
from tests.scenarios.runner import Played, _observe, _stock, check_invariants

pytestmark = pytest.mark.db


def _invariants_hold(db_session, clock, call, stock_before, results=()):
    played = Played(
        session_id=call,
        retailer_id="R002",
        distributor_id="D001",
        results=list(results),
        stock_before=stock_before,
    )
    _observe(db_session, clock, played)
    assert check_invariants(db_session, played) == []
    return played


def _escalations(db_session, call):
    return [
        e.reason_code
        for e in db_session.scalars(select(Escalation).where(Escalation.session_id == call))
    ]


def _drafts(db_session, call):
    return list(db_session.scalars(select(OrderDraft).where(OrderDraft.call_session_id == call)))


# --- dropped calls -------------------------------------------------------------------------


def test_saffola_oil_5_then_hang_up_leaves_no_order_and_no_confirmed_draft(
    db_session, clock, adapter, call
):
    """Plan M12 acceptance: the retailer starts an order and the line drops mid-sentence."""
    before = _stock(db_session, "D001")
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", sku_id="P006", quantity=5, selling_unit="1-litre pack"),
                reply("Ji, Saffola Gold 5 pack. Aur kuch?"),
            ]
        ),
        "Saffola oil 5",
    )

    assert end_on_disconnect(db_session, clock, call) == "DISCONNECTED"

    drafts = _drafts(db_session, call)
    assert [(d.status, d.cancel_reason) for d in drafts] == [("CANCELLED", "DISCONNECTED")]
    assert db_session.scalars(select(Confirmation)).all() == []
    assert db_session.scalars(select(Order)).all() == [] and adapter.received == []
    assert campaigns.get_session(db_session, call).outcome == "DISCONNECTED"
    assert db_session.get(Conversation, call).ended
    played = _invariants_hold(db_session, clock, call, before)
    assert played.stock_after == before


def test_a_dropped_call_is_settled_once(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    assert end_on_disconnect(db_session, clock, call) == "DISCONNECTED"
    assert end_on_disconnect(db_session, clock, call) is None  # a second hang-up changes nothing
    with pytest.raises(AppError) as exc:
        _turn(db_session, clock, adapter, call, FakeLLM([reply("Hello?")]), "hello")
    assert exc.value.code == "CALL_ALREADY_ENDED"


def test_a_drop_during_the_read_back_cancels_without_a_confirmation(
    db_session, clock, adapter, call
):
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [tool("update_order_draft", **ORDER_LINE), tool("validate_order"), reply("Confirm?")]
        ),
        "Parachute 500 ml ke das",
    )
    end_on_disconnect(db_session, clock, call)
    assert [(d.status, d.cancel_reason) for d in _drafts(db_session, call)] == [
        ("CANCELLED", "DISCONNECTED")
    ]
    assert db_session.scalars(select(Confirmation)).all() == []


def test_a_drop_before_the_greeting_still_records_the_outcome(db_session, clock):
    call = live_session(db_session, "R002", clock)  # connected, never opened
    assert end_on_disconnect(db_session, clock, call) == "DISCONNECTED"
    assert campaigns.get_session(db_session, call).status == "ENDED"


def test_a_drop_after_the_order_was_placed_records_the_order(db_session, clock, adapter, call):
    before = _stock(db_session, "D001")
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    built = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), tool("validate_order"), reply("OK?")]),
        "Parachute 500 ml ke das",
    )
    done = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("record_order_confirmation"), tool("submit_order"), reply("Ho gaya.")]),
        "haan, confirm kar do",
    )
    assert end_on_disconnect(db_session, clock, call) == "ORDER_SUBMITTED"
    order_id = orders.order_ids_for_call(db_session, call)[0]
    assert campaigns.get_session(db_session, call).order_id == order_id
    _invariants_hold(db_session, clock, call, before, [built, done])


def test_a_drop_after_a_yes_but_before_submission_keeps_the_order_for_retry(
    db_session, clock, adapter, call
):
    """The retailer confirmed that exact version: it is not dropped, it is submitted later
    with its own key and a person checks it went through once."""
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), tool("validate_order"), reply("OK?")]),
        "Parachute 500 ml ke das",
    )
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("record_order_confirmation"), reply("Ji.")]),  # the model stops short
        "haan, confirm kar do",
    )
    assert end_on_disconnect(db_session, clock, call) == "DISCONNECTED"
    (draft,) = _drafts(db_session, call)
    assert (draft.status, draft.failure_code) == ("CONFIRMED", "SUBMISSION_PENDING")
    assert _escalations(db_session, call) == ["ORDER_SUBMISSION_PENDING"]

    assert orders.retry_pending_submissions(db_session, clock, adapter) == {
        draft.draft_id: "SUBMITTED"
    }
    assert len(adapter.received) == 1


# --- the order system does not answer, inside a call --------------------------------------


def test_an_unanswered_submission_is_pending_never_claimed_and_handed_to_a_person(
    db_session, clock, adapter, call
):
    before = _stock(db_session, "D001")
    adapter.fail_next = [OMSUnavailable("timeout")] * orders.SUBMIT_ATTEMPTS
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), tool("validate_order"), reply("OK?")]),
        "Parachute 500 ml ke das",
    )
    done = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("record_order_confirmation"),
                tool("submit_order"),
                reply("Aapka order successfully place ho gaya hai!"),  # the model gets it wrong
            ]
        ),
        "haan, confirm kar do",
    )
    submit = next(r for r in done.tool_calls if r.name == "submit_order")
    assert submit.ok and submit.data["status"] == "PENDING" and "instruction" in submit.data
    assert done.submitted_order is None
    assert done.guard_reason == "ORDER_CLAIM_WITHOUT_SUBMISSION"  # never told it was placed
    assert _escalations(db_session, call) == ["ORDER_SUBMISSION_PENDING"]
    _invariants_hold(db_session, clock, call, before)

    # The call drops; the order system comes back; the pending order is placed exactly once.
    end_on_disconnect(db_session, clock, call)
    (draft,) = _drafts(db_session, call)
    assert draft.status == "CONFIRMED"  # kept, not cancelled
    assert orders.retry_pending_submissions(db_session, clock, adapter) == {
        draft.draft_id: "SUBMITTED"
    }
    assert len(db_session.scalars(select(Order)).all()) == 1


def test_the_model_is_told_whether_a_failure_is_worth_retrying(db_session, clock, adapter, call):
    adapter.fail_next = [OMSUnavailable("timeout")] * orders.SUBMIT_ATTEMPTS
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), tool("validate_order"), reply("OK?")]),
        "Parachute 500 ml ke das",
    )
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("record_order_confirmation"), tool("submit_order"), reply("Ji.")]),
        "haan, confirm kar do",
    )
    llm = FakeLLM(
        [
            tool("update_order_draft", sku_id="P001", quantity=12, selling_unit="piece"),
            tool("find_products", text=""),
            reply("Ji."),
        ]
    )
    _turn(db_session, clock, adapter, call, llm, "12 kar do")
    payloads = [m.content for m in llm.calls[-1][0] if m.role == "tool"]
    assert '"code": "SUBMISSION_PENDING"' in payloads[0] and '"retryable": true' in payloads[0]
    assert '"code": "INVALID_ARGUMENTS"' in payloads[1] and '"retryable": false' in payloads[1]


# --- the model fails -----------------------------------------------------------------------


class Transient(LLMError):
    retryable = True


def test_a_transient_model_failure_is_retried_once(db_session, clock, adapter, call):
    attempts = []

    def flaky(messages):
        attempts.append(1)
        if len(attempts) == 1:
            raise Transient("HTTP 529 overloaded")
        return reply("Ji, boliye.")

    _open(db_session, clock, adapter, call)
    result = _turn(db_session, clock, adapter, call, FakeLLM(flaky), "haan ji")
    assert result.fallback_used is False and result.reply == "Ji, boliye." and len(attempts) == 2


def test_a_timeout_or_a_permanent_failure_is_not_retried(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    for error in (LLMTimeout("slow"), LLMError("HTTP 400 bad request")):
        llm = FakeLLM(error=error)
        result = _turn(db_session, clock, adapter, call, llm, "haan ji")
        assert result.fallback_used is True and len(llm.calls) == 1


def test_repeated_model_failures_hand_the_call_to_a_person_and_close_it(
    db_session, clock, adapter, call
):
    """NFR-44: after the controlled fallback on consecutive turns the call is not left looping;
    it is escalated and closed politely in its language, and an open order is cancelled."""
    before = _stock(db_session, "D001")
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), reply("Ji, das piece.")]),
        "Parachute 500 ml ke das",
    )
    down = LLMError("HTTP 400")
    results = [
        _turn(db_session, clock, adapter, call, FakeLLM(error=down), "hello?")
        for _ in range(ESCALATE_AFTER_FALLBACKS)
    ]
    assert all(r.fallback_used for r in results)
    assert not results[-2].ended
    last = results[-1]
    assert last.ended and last.reply == TECHNICAL_GOODBYES["Hindi"]
    assert _escalations(db_session, call) == ["PROVIDER_FAILURE"]
    assert campaigns.get_session(db_session, call).outcome == "ESCALATED"
    assert [(d.status, d.cancel_reason) for d in _drafts(db_session, call)] == [
        ("CANCELLED", "DISCONNECTED")
    ]
    _invariants_hold(db_session, clock, call, before)


def test_a_good_turn_resets_the_count_of_failures(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    down = LLMError("HTTP 400")
    for _ in range(ESCALATE_AFTER_FALLBACKS - 1):
        _turn(db_session, clock, adapter, call, FakeLLM(error=down), "hello?")
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji.")]), "haan ji")
    result = _turn(db_session, clock, adapter, call, FakeLLM(error=down), "hello?")
    assert not result.ended and _escalations(db_session, call) == []
