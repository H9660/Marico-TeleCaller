"""A rude line does not end the call, and a complaint is taken down before anyone is handed
anything (ADR-018 amendment and ADR-022, owner 2026-12-13)."""

import pytest
from sqlalchemy import select

from app.agent.llm import FakeLLM
from app.agent.models import Conversation
from app.agent.orchestrator import open_conversation, run_turn
from app.followups.models import Escalation
from app.orders import service as orders
from app.orders.models import Order, OrderComplaint
from tests.agent.conftest import reply, tool

pytestmark = pytest.mark.db

LINE = dict(sku_id="P001", quantity=10, selling_unit="piece")


def _turn(db_session, clock, adapter, call, llm, utterance):
    return run_turn(db_session, clock, llm, adapter, call, utterance)


def _ready(db_session, clock, adapter, call):
    open_conversation(db_session, clock, call)
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Namaste.")]), None)
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji.")]), "Haan ji, boliye")


def _order(db_session, clock, adapter, call) -> str:
    """An order of 10 Parachute 500 ml, submitted on this call."""
    build = FakeLLM(
        [tool("update_order_draft", **LINE), tool("validate_order"), reply("10 piece?")]
    )
    _turn(db_session, clock, adapter, call, build, "Parachute 500 ml ke 10 piece")
    place = FakeLLM(
        [tool("record_order_confirmation"), tool("submit_order"), reply("Order ho gaya.")]
    )
    result = _turn(db_session, clock, adapter, call, place, "haan confirm kar do")
    return result.submitted_order.order_id


def _escalations(db_session, call) -> list[str]:
    rows = db_session.scalars(select(Escalation).where(Escalation.session_id == call))
    return [row.reason_code for row in rows]


def test_one_rude_line_does_not_end_the_call_or_stop_the_order(db_session, clock, adapter, call):
    _ready(db_session, clock, adapter, call)
    llm = FakeLLM(
        [
            tool("end_call", outcome="ESCALATED"),
            tool("escalate_to_human", reason_code="ABUSIVE_LANGUAGE", summary="Rude."),
            tool("update_order_draft", **LINE),
            reply("Ji, 10 piece."),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "arey bewakoof, 10 piece bhej de")
    assert [c.code for c in result.tool_calls] == ["CALL_CONTINUES", "CALL_CONTINUES", "OK"]
    assert not result.ended and result.sentiment_level == "ABUSIVE" and result.selling_paused
    assert _escalations(db_session, call) == []
    assert [line.quantity for line in result.draft.lines] == [10]


def test_abuse_reported_only_by_the_model_is_counted_once_a_turn(db_session, clock, adapter, call):
    _ready(db_session, clock, adapter, call)
    llm = FakeLLM(
        [
            tool("report_sentiment", level="ABUSIVE"),
            tool("report_sentiment", level="ABUSIVE"),
            reply("Ji."),
        ]
    )
    _turn(db_session, clock, adapter, call, llm, "kuch ulta seedha")
    assert db_session.get(Conversation, call).abusive_turns == 1


def test_a_complaint_is_registered_and_the_order_record_is_left_alone(
    db_session, clock, adapter, call
):
    _ready(db_session, clock, adapter, call)
    order_id = _order(db_session, clock, adapter, call)
    before = db_session.get(Order, order_id).record
    llm = FakeLLM(
        [
            tool("get_retailer_context"),
            tool(
                "register_order_complaint",
                order_id=order_id,
                issue_type="WRONG_QUANTITY",
                items=[{"sku_id": "P001", "received_quantity": 5, "expected_quantity": 10}],
                description="Only 5 of 10 arrived.",
            ),
            reply("Shikayat darj ho gayi hai."),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "10 mangaye the, 5 hi aaye")
    assert [c.code for c in result.tool_calls] == ["OK", "OK"]
    assert not result.ended  # the call goes on
    complaint = db_session.scalar(select(OrderComplaint))
    assert (complaint.order_id, complaint.status) == (order_id, "OPEN")
    assert complaint.items == [
        {"sku_id": "P001", "ordered_quantity": 10, "received_quantity": 5, "expected_quantity": 10}
    ]
    order = db_session.get(Order, order_id)
    assert order.complaint_status == "DISPUTED" and order.record == before
    assert _escalations(db_session, call) == ["PREVIOUS_ORDER_COMPLAINT"]
    assert [c.complaint_id for c in orders.list_complaints(db_session, "R002")] == [
        complaint.complaint_id
    ]


def test_a_complaint_cannot_be_handed_over_before_it_is_registered(
    db_session, clock, adapter, call
):
    _ready(db_session, clock, adapter, call)
    llm = FakeLLM(
        [
            tool("escalate_to_human", reason_code="PREVIOUS_ORDER_COMPLAINT", summary="Short."),
            reply("Kaunsa product galat tha?"),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "pichhli baar maal kam aaya")
    assert [c.code for c in result.tool_calls] == ["REGISTER_COMPLAINT_FIRST"]
    assert _escalations(db_session, call) == []


@pytest.mark.parametrize(
    ("order_id", "sku_id", "code"),
    [("ORD_NOT_THEIRS", "P001", "ORDER_NOT_FOUND"), (None, "P999", "UNKNOWN_SKU")],
)
def test_a_complaint_about_something_unknown_is_refused(
    db_session, clock, adapter, call, order_id, sku_id, code
):
    _ready(db_session, clock, adapter, call)
    llm = FakeLLM(
        [
            tool(
                "register_order_complaint",
                order_id=order_id,
                issue_type="OTHER",
                items=[{"sku_id": sku_id}],
                description="Something was wrong.",
            ),
            reply("Ek baar phir batayenge?"),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "galat maal aaya")
    assert [c.code for c in result.tool_calls] == [code]
    assert db_session.scalar(select(OrderComplaint)) is None


def test_a_product_that_was_not_in_the_order_is_refused(db_session, clock, adapter, call):
    _ready(db_session, clock, adapter, call)
    order_id = _order(db_session, clock, adapter, call)
    llm = FakeLLM(
        [
            tool(
                "register_order_complaint",
                order_id=order_id,
                issue_type="WRONG_ITEM",
                items=[{"sku_id": "P002"}],
                description="A different product came.",
            ),
            reply("Ji."),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "galat cheez aayi")
    assert [c.code for c in result.tool_calls] == ["SKU_NOT_IN_ORDER"]
    assert db_session.get(Order, order_id).complaint_status is None


def test_complaining_needs_a_confirmed_identity(db_session, clock, adapter, call):
    open_conversation(db_session, clock, call)
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Namaste.")]), None)
    llm = FakeLLM(
        [
            tool("register_order_complaint", issue_type="OTHER", description="Short."),
            reply("Aap dukaan se bol rahe hain?"),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "maal kam aaya")
    assert [c.code for c in result.tool_calls] == ["IDENTITY_NOT_CONFIRMED"]
