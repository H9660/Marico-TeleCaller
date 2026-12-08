"""Identity before any personal disclosure (plan A-5, CS15), and the backend-owned order ID
on end_call (ADR-001). Mock data: wording variants the workbook does not contain."""

import pytest

from app.agent.models import Conversation
from app.agent.orchestrator import open_conversation, run_turn
from app.agent.policy import state_instructions
from app.agent.sentiment import SentimentState, detect_signals
from tests.agent.conftest import FakeLLM, reply, tool

pytestmark = pytest.mark.db


@pytest.mark.parametrize(
    "text",
    ["Haan ji", "Ji boliye", "Yes, speaking", "Main hi bol raha hoon", "haan boliye kya chahiye"],
)
def test_confirmation_phrases(text):
    signals = detect_signals(text)
    assert signals.identity_confirmed and not signals.identity_denied


@pytest.mark.parametrize(
    "text",
    ["Yeh wrong number hai", "galat number", "Is naam ka koi nahi hai yahan", "wrong shop bhai"],
)
def test_denial_phrases(text):
    assert detect_signals(text).identity_denied


@pytest.mark.parametrize(
    "text",
    ["nahi chahiye", "This is not what I want", "galat quantity aayi thi", "kaun bol raha hai"],
)
def test_ordinary_words_are_neither(text):
    signals = detect_signals(text)
    assert not signals.identity_denied and not signals.identity_confirmed


def _turn(db_session, clock, adapter, call, steps, utterance):
    return run_turn(db_session, clock, FakeLLM(steps), adapter, call, utterance)


def _codes(result):
    return [(r.name, r.code) for r in result.tool_calls]


def test_history_waits_for_confirmation(db_session, clock, adapter, call):
    open_conversation(db_session, clock, call)
    opening = _turn(
        db_session, clock, adapter, call, [tool("get_retailer_context"), reply("Namaste.")], None
    )
    assert _codes(opening) == [("get_retailer_context", "IDENTITY_NOT_CONFIRMED")]
    unclear = _turn(
        db_session,
        clock,
        adapter,
        call,
        [tool("get_recommendations"), reply("Kya main Modern Kirana se baat kar rahi hoon?")],
        "Kaun bol raha hai?",
    )
    assert _codes(unclear) == [("get_recommendations", "IDENTITY_NOT_CONFIRMED")]
    confirmed = _turn(
        db_session,
        clock,
        adapter,
        call,
        [tool("get_retailer_context"), reply("Ji.")],
        "Haan ji, boliye",
    )
    assert _codes(confirmed) == [("get_retailer_context", "OK")]
    assert db_session.get(Conversation, call).identity == "CONFIRMED"


def test_a_denial_stops_history_and_sales_but_not_closing(db_session, clock, adapter, call):
    open_conversation(db_session, clock, call)
    _turn(db_session, clock, adapter, call, [reply("Namaste.")], None)
    _turn(db_session, clock, adapter, call, [reply("Ji.")], "Haan ji")  # confirmed first...
    denied = _turn(  # ...then the person realises it is the wrong shop
        db_session,
        clock,
        adapter,
        call,
        [
            tool("get_retailer_context"),
            tool("update_order_draft", sku_id="P001", quantity=1, selling_unit="piece"),
            tool("find_products", text="Parachute"),
            tool("end_call", outcome="WRONG_PERSON"),
            reply("Maaf kijiye."),
        ],
        "Arre, yeh galat dukaan hai, wrong number",
    )
    assert _codes(denied) == [
        ("get_retailer_context", "IDENTITY_DENIED"),
        ("update_order_draft", "IDENTITY_DENIED"),
        ("find_products", "OK"),  # the catalogue is public: nothing about the shop
        ("end_call", "OK"),
    ]
    assert db_session.get(Conversation, call).identity == "DENIED"


def test_policy_tells_the_model_what_identity_allows():
    state = SentimentState()
    assert "WRONG_PERSON" in state_instructions(state, abuse_stopped=False, identity="DENIED")
    assert "confirm" in state_instructions(state, abuse_stopped=False, identity="PENDING").lower()
    assert "identity" not in state_instructions(state, abuse_stopped=False).lower()


def _ordered(db_session, clock, adapter, call):
    open_conversation(db_session, clock, call)
    _turn(db_session, clock, adapter, call, [reply("Namaste.")], None)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        [
            tool("update_order_draft", sku_id="P001", quantity=2, selling_unit="piece"),
            tool("validate_order"),
            reply("2 piece. Confirm?"),
        ],
        "Haan ji, Parachute 500 ml ke 2",
    )
    done = _turn(
        db_session,
        clock,
        adapter,
        call,
        [tool("record_order_confirmation"), tool("submit_order"), reply("Ho gaya.")],
        "Haan, confirm kar do",
    )
    return done.submitted_order.order_id


def test_end_call_takes_the_order_id_from_the_backend(db_session, clock, adapter, call):
    order_id = _ordered(db_session, clock, adapter, call)
    from app.campaigns.models import CallSession

    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        [tool("end_call", outcome="ORDER_SUBMITTED"), reply("Dhanyavaad.")],
        "Shukriya",
    )
    assert _codes(result) == [("end_call", "OK")]
    assert db_session.get(CallSession, call).order_id == order_id


def test_end_call_refuses_an_order_id_from_another_call(db_session, clock, adapter, call):
    _ordered(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        [tool("end_call", outcome="ORDER_SUBMITTED", order_id="ORD_INVENTED"), reply("Ji.")],
        "Shukriya",
    )
    assert _codes(result) == [("end_call", "UNKNOWN_ORDER")]
    assert db_session.get(Conversation, call).ended is False


def test_end_call_refuses_an_order_outcome_without_an_order(db_session, clock, adapter, call):
    open_conversation(db_session, clock, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        [tool("end_call", outcome="ORDER_SUBMITTED"), reply("Ji.")],
        None,
    )
    assert _codes(result) == [("end_call", "NO_ORDER_SUBMITTED")]
