"""A box quantity is never turned into pieces on the model's say-so (ADR-007 amendment).

Replays the live call SESSION_28B2F437EE11408C (2026-12-12): the retailer said "10 box", the
model passed retailer_stated_units_per_pack=1, which nobody had said, and the order became 10
pieces.
"""

import pytest

from app.agent.llm import FakeLLM
from app.agent.models import Conversation
from app.agent.orchestrator import open_conversation, run_turn
from tests.agent.conftest import reply, tool

pytestmark = pytest.mark.db

SKU = "P002"  # Parachute Coconut Oil 200 ml, 84 in stock at R002's distributor
BOX_ORDER = "Coconut oil 200 ml के 10 box भेज दो।"


def _turn(db_session, clock, adapter, call, llm, utterance):
    return run_turn(db_session, clock, llm, adapter, call, utterance)


def _ready(db_session, clock, adapter, call):
    open_conversation(db_session, clock, call)
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Namaste.")]), None)
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji, boliye.")]), "हाँ जी, बोलो")


def _resolve(**args):
    return tool("resolve_quantity_unit", sku_id=SKU, **args)


def _pending(db_session, call) -> str:
    return db_session.get(Conversation, call).pending_packs


def test_a_pack_size_the_retailer_did_not_say_is_ignored_and_no_line_is_written(
    db_session, clock, adapter, call
):
    _ready(db_session, clock, adapter, call)
    llm = FakeLLM(
        [
            _resolve(
                quantity_text="10 box",
                quantity=10,
                spoken_unit="box",
                retailer_stated_units_per_pack=1,  # nobody said this
            ),
            tool("update_order_draft", sku_id=SKU, quantity=10, selling_unit="piece"),
            reply("Ek box mein kitne pieces hote hain?"),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, BOX_ORDER)
    resolved, written = result.tool_calls
    assert resolved.data["resolved"] is False and resolved.data["requires_clarification"] is True
    assert "did not say" in resolved.data["detail"]["claim_ignored"]
    assert (written.ok, written.code) == (False, "PACK_SIZE_UNKNOWN")
    assert not result.draft or result.draft.lines == []  # the order is still empty
    assert SKU in _pending(db_session, call)


def test_the_line_stays_blocked_until_the_retailer_gives_a_number(db_session, clock, adapter, call):
    _ready(db_session, clock, adapter, call)
    ask = FakeLLM([_resolve(quantity_text="10 box", spoken_unit="box"), reply("Kitne pieces?")])
    _turn(db_session, clock, adapter, call, ask, BOX_ORDER)
    # The retailer says nothing about the box's content; the model tries to write 10 anyway.
    llm = FakeLLM(
        [
            tool("update_order_draft", sku_id=SKU, quantity=10, selling_unit="piece"),
            reply("Ek box mein kitne pieces hote hain?"),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "आप ही बताओ, box में कितने होते हैं?")
    assert result.tool_calls[0].code == "PACK_SIZE_UNKNOWN"
    assert not result.draft or result.draft.lines == []


def test_a_pack_size_the_retailer_says_is_multiplied_and_unblocks_the_line(
    db_session, clock, adapter, call
):
    _ready(db_session, clock, adapter, call)
    ask = FakeLLM([_resolve(quantity_text="3 box", spoken_unit="box"), reply("Kitne pieces?")])
    _turn(db_session, clock, adapter, call, ask, "Coconut oil 200 ml के 3 box भेज दो।")
    assert SKU in _pending(db_session, call)
    llm = FakeLLM(
        [
            _resolve(
                quantity_text="3 box",
                quantity=3,
                spoken_unit="box",
                retailer_stated_units_per_pack=12,
            ),
            tool(
                "update_order_draft",
                sku_id=SKU,
                quantity=36,
                selling_unit="piece",
                unit_resolution="RETAILER_STATED",
            ),
            reply("Theek hai, 36 pieces."),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "एक box में 12 होते हैं")
    resolved, written = result.tool_calls
    assert resolved.data["resolved"] is True and resolved.data["canonical_quantity"] == 36
    assert written.ok
    assert [(line.sku_id, line.quantity) for line in result.draft.lines] == [(SKU, 36)]
    assert SKU not in _pending(db_session, call)


def test_a_plain_count_after_the_box_question_unblocks_the_line(db_session, clock, adapter, call):
    """The retailer answers "just 10 pieces": a resolved plain count, not a guess."""
    _ready(db_session, clock, adapter, call)
    ask = FakeLLM([_resolve(quantity_text="10 box", spoken_unit="box"), reply("Kitne pieces?")])
    _turn(db_session, clock, adapter, call, ask, BOX_ORDER)
    llm = FakeLLM(
        [
            _resolve(quantity_text="10 piece", quantity=10, spoken_unit="piece"),
            tool("update_order_draft", sku_id=SKU, quantity=10, selling_unit="piece"),
            reply("Theek hai, 10 pieces."),
        ]
    )
    result = _turn(db_session, clock, adapter, call, llm, "नहीं, बस 10 piece भेज दो")
    assert result.tool_calls[0].data["resolved"] is True and result.tool_calls[1].ok
    assert [(line.sku_id, line.quantity) for line in result.draft.lines] == [(SKU, 10)]
    assert SKU not in _pending(db_session, call)


def test_the_prompt_never_lets_the_agent_suggest_a_pack_size_and_confirms_once():
    from app.agent.policy import POLICY_PROMPT

    assert "never state, assume or suggest how many pieces are in one" in POLICY_PROMPT
    assert "Ask for confirmation once" in POLICY_PROMPT
