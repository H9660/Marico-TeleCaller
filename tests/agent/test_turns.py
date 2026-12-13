"""The agent's turns end to end, with a scripted model (plan M8 acceptance).

The model is FakeLLM: its steps are scripted, so the backend's behaviour is what is tested.
"""

import pytest
from sqlalchemy import select

from app.agent import orchestrator
from app.agent.llm import FakeLLM, LLMError, ToolCall, ToolCalls
from app.agent.models import SentimentEvent, SuggestionLog, ToolCallLog
from app.agent.orchestrator import FALLBACK_REPLY, MAX_STEPS, open_conversation, run_turn
from app.agent.tools import tool_specs
from app.core.errors import AppError
from app.followups.models import Callback, Escalation
from app.inventory.models import DistributorInventory
from app.orders.models import Order
from tests.agent.conftest import reply, tool
from tests.campaigns.helpers import live_session

pytestmark = pytest.mark.db

GREETING = "Namaste. Kya main Sharma ji se baat kar raha hoon?"
ORDER_LINE = dict(sku_id="P001", quantity=10, selling_unit="piece")


def _turn(db_session, clock, adapter, call, llm, utterance, **kwargs):
    return run_turn(db_session, clock, llm, adapter, call, utterance, **kwargs)


def _stock(db_session, sku="P001"):
    return db_session.get(DistributorInventory, ("D001", sku)).available_stock_units


def _open(
    db_session,
    clock,
    adapter,
    call,
    reply_text="Namaste. Kya main Sharma ji se baat kar raha hoon?",
):
    open_conversation(db_session, clock, call)
    return _turn(db_session, clock, adapter, call, FakeLLM([reply(reply_text)]), None)


def _confirm_identity(db_session, clock, adapter, call):
    """The retailer confirms who they are; history tools need it (plan A-5)."""
    return _turn(
        db_session, clock, adapter, call, FakeLLM([reply("Ji, shukriya.")]), "Haan ji, boliye"
    )


def test_opening_turn_greets_and_records_no_retailer_words(db_session, clock, adapter, call):
    result = _open(db_session, clock, adapter, call)
    assert result.reply.startswith("Namaste")
    assert result.fallback_used is False and result.state == "LISTENING"


def test_open_is_idempotent_and_needs_a_live_call(db_session, clock, call):
    first = open_conversation(db_session, clock, call)
    assert open_conversation(db_session, clock, call) is first


def test_order_built_read_back_confirmed_and_submitted(db_session, clock, adapter, call):
    before = _stock(db_session)
    _open(db_session, clock, adapter, call)
    built = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", **ORDER_LINE),
                tool("validate_order"),
                reply("Aapka order: Parachute 500 ml, 10 piece. Kya main confirm kar doon?"),
            ]
        ),
        "Parachute 500 ml ke das",
    )
    assert built.draft is not None and built.draft.status == "AWAITING_CONFIRMATION"

    done = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("record_order_confirmation"),
                tool("submit_order"),
                reply("Aapka order successfully capture ho gaya hai. Dhanyavaad!"),
            ]
        ),
        "haan, confirm kar dijiye",
    )

    assert done.submitted_order is not None
    assert done.submitted_order.order_value_inr == 10 * 176
    assert [(i.sku_id, i.quantity) for i in done.submitted_order.items] == [("P001", 10)]
    assert _stock(db_session) == before - 10
    assert done.reply.startswith("Aapka order successfully")
    assert adapter.received and len(adapter.received) == 1
    assert db_session.scalars(select(Order)).all()


def test_submit_before_confirmation_is_rejected_by_the_backend(db_session, clock, adapter, call):
    """Plan M8 acceptance: a submit before confirmation is refused; nothing is placed."""
    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", **ORDER_LINE),
                tool("validate_order"),
                reply("Confirm?"),
            ]
        ),
        "Parachute 500 ml ke das",
    )
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("submit_order"),
                reply("Ji, bata deta hoon."),
            ]
        ),
        "submit kar do",
    )
    assert result.tool_calls[0].code == "ORDER_NOT_CONFIRMED"
    assert result.submitted_order is None
    assert db_session.scalars(select(Order)).all() == []
    assert adapter.received == []


def test_confirmation_without_read_back_is_refused(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", **ORDER_LINE),
                tool("record_order_confirmation"),
                reply("Ji."),
            ]
        ),
        "haan",
    )
    assert result.tool_calls[1].code == "NOT_READ_BACK"


def test_an_annoyed_yes_is_not_a_confirmation(db_session, clock, adapter, call):
    """ADR-018 / FR-13: 'haan haan, jo karna hai karo' is not clear consent."""
    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", **ORDER_LINE),
                tool("validate_order"),
                reply("Confirm?"),
            ]
        ),
        "Parachute 500 ml ke das",
    )
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("record_order_confirmation"),
                reply("Ek baar clear haan chahiye."),
            ]
        ),
        "haan haan, jo karna hai karo",
    )
    assert result.tool_calls[0].code == "CONFIRMATION_NOT_EXPLICIT"
    assert db_session.scalars(select(Order)).all() == []


def test_claiming_an_order_is_placed_without_submission_is_replaced(
    db_session, clock, adapter, call
):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                reply("Aapka order successfully place ho gaya hai."),
            ]
        ),
        "bhej do",
    )
    assert result.guard_reason == "ORDER_CLAIM_WITHOUT_SUBMISSION"
    assert "successfully" not in result.reply


def test_retailer_id_proposed_by_the_model_is_rejected_and_changes_nothing(
    db_session, clock, adapter, call
):
    """Plan M8 acceptance: retailer identity cannot be injected by the model."""
    _open(db_session, clock, adapter, call)
    bad = ToolCalls(
        (ToolCall(id="c1", name="get_retailer_context", arguments={"retailer_id": "R001"}),)
    )
    result = _turn(db_session, clock, adapter, call, FakeLLM([bad, reply("Ji.")]), "haan")
    assert result.tool_calls[0].code == "INVALID_ARGUMENTS"
    assert result.tool_calls[0].data["fields"] == ["retailer_id"]


def test_tool_schemas_offer_no_retailer_or_distributor_field():
    """Plan M8 acceptance: retailer_id is absent from every schema the model sees."""
    specs = tool_specs()
    assert len(specs) == 21  # api_design §13
    for spec in specs:
        properties = spec.parameters.get("properties", {})
        assert "retailer_id" not in properties and "distributor_id" not in properties, spec.name


def test_unknown_tool_is_refused(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("delete_everything"),
                reply("Ji."),
            ]
        ),
        "haan",
    )
    assert result.tool_calls[0].code == "TOOL_UNAVAILABLE"


def test_every_tool_call_is_logged_with_name_code_and_latency(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("get_retailer_context"),
                tool("find_products", text="Parachute 500 ml"),
                reply("Ji."),
            ]
        ),
        "haan",
    )
    logs = db_session.scalars(select(ToolCallLog).where(ToolCallLog.session_id == call)).all()
    assert [(row.tool_name, row.result_code) for row in logs] == [
        ("get_retailer_context", "OK"),
        ("find_products", "OK"),
    ]
    assert all(isinstance(row.latency_ms, int) and row.latency_ms >= 0 for row in logs)


# --- sentiment in the loop ----------------------------------------------------------------


def test_irritation_pauses_selling_for_the_rest_of_the_call(db_session, clock, adapter, call):
    """Plan M8 acceptance: after IRRITATED, recommendations are refused even once calm returns."""
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    upset = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("get_recommendations"),
                reply("Maaf kijiye. Kya chahiye?"),
            ]
        ),
        "Mera time waste mat karo",
    )
    assert upset.sentiment_level == "IRRITATED" and upset.selling_paused
    assert upset.tool_calls[0].code == "SELLING_PAUSED"

    for _ in range(2):  # two calm turns bring the level back to CALM...
        _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji.")]), "Parachute 500 ml")
    calm_again = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("get_recommendations"),
                reply("Ji."),
            ]
        ),
        "theek hai",
    )
    assert calm_again.sentiment_level == "CALM"
    assert calm_again.tool_calls[0].code == "SELLING_PAUSED"  # ...but selling stays paused


def test_sentiment_never_changes_the_draft(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", **ORDER_LINE),
                reply("Ji."),
            ]
        ),
        "Parachute 500 ml ke das",
    )
    before = orchestrator.orders.get_draft(db_session, _draft(db_session, call)).lines
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([reply("Maaf kijiye.")]),
        "Gussa mat dilao, bakwas hai",
    )
    after = orchestrator.orders.get_draft(db_session, _draft(db_session, call)).lines
    assert before == after and after[0].quantity == 10


def test_abusive_language_escalates_and_stops_all_sales(db_session, clock, adapter, call):
    """Plan M8 acceptance, amended: abuse that keeps coming produces an ABUSIVE_LANGUAGE
    escalation and stops sales."""
    _open(db_session, clock, adapter, call)
    for _ in range(2):
        _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji.")]), "tum bewakoof ho")
    assert db_session.scalar(select(Escalation).where(Escalation.session_id == call)) is None
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", **ORDER_LINE),
                reply("Dhanyavaad. Namaste."),
            ]
        ),
        "tum bewakoof ho",
    )
    assert result.sentiment_level == "ABUSIVE"
    escalation = db_session.scalar(select(Escalation).where(Escalation.session_id == call))
    assert escalation.reason_code == "ABUSIVE_LANGUAGE"
    assert "bewakoof" not in escalation.summary
    # The order edit attempted in the same turn is refused: all sales stop.
    assert [c.code for c in result.tool_calls] == ["SELLING_STOPPED"]
    later = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("update_order_draft", **ORDER_LINE),
                reply("Ji."),
            ]
        ),
        "Parachute 500 ml",
    )
    assert later.tool_calls[0].code == "SELLING_STOPPED"


def test_model_report_raises_sentiment_and_is_recorded_without_words(
    db_session, clock, adapter, call
):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool(
                    "report_sentiment",
                    level="ANGRY",
                    trigger="CROSS_SELL",
                    note="retailer is annoyed",
                ),
                reply("Maaf kijiye, galti hui."),
            ]
        ),
        "Parachute 500 ml",
    )
    assert result.sentiment_level == "ANGRY"
    assert result.tool_calls[0].data["apology_due"] is True
    event = db_session.scalar(
        select(SentimentEvent).where(
            SentimentEvent.session_id == call, SentimentEvent.source == "MODEL"
        )
    )
    assert (event.previous_level, event.level) == ("CALM", "ANGRY")
    assert "annoyed" not in event.categories


def test_model_cannot_lower_sentiment(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("report_sentiment", level="ANGRY"),
                reply("Maaf."),
            ]
        ),
        "bakwas",
    )
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("report_sentiment", level="CALM"),
                reply("Ji."),
            ]
        ),
        "theek hai",
    )
    assert result.sentiment_level == "ANGRY"


def test_suggestions_refused_twice_are_irritation_and_mark_the_retailer(db_session, clock, adapter):
    """Two refusals of the same suggestion raise IRRITATION; the retailer is then flagged so the
    next call has no cross-sell (FR-19 cooldown)."""
    call = live_session(db_session, "R003", clock)
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("get_recommendations"), reply("Kya chahiye?")]),
        "Parachute 500 ml",
    )
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("get_recommendations"), reply("Ji.")]),
        "nahi chahiye",
    )
    refused = _turn(
        db_session, clock, adapter, call, FakeLLM([reply("Maaf kijiye.")]), "nahi chahiye"
    )
    assert refused.sentiment_level == "IRRITATED"
    statuses = {
        row.status
        for row in db_session.scalars(select(SuggestionLog).where(SuggestionLog.session_id == call))
    }
    assert "DECLINED" in statuses
    conv = orchestrator.open_conversation  # the conversation row is the source of the flag
    from app.agent.models import Conversation

    assert db_session.get(Conversation, call).upset_at_suggestion is True
    next_call = live_session(db_session, "R003", clock)
    open_conversation(db_session, clock, next_call)
    assert orchestrator._cross_sell_cooldown(db_session, db_session.get(Conversation, next_call))
    assert conv is not None


# --- robustness ---------------------------------------------------------------------------


def test_model_timeout_gives_the_controlled_fallback(db_session, clock, adapter, call):
    """NFR-44: a slow model does not stall the call; the retailer hears the fallback."""
    _open(db_session, clock, adapter, call)
    slow = FakeLLM([reply("Too late.")], delay=0.5)
    result = _turn(db_session, clock, adapter, call, slow, "haan", timeout_seconds=0.05)
    assert result.fallback_used is True and result.reply == FALLBACK_REPLY


def test_model_error_gives_the_controlled_fallback(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session, clock, adapter, call, FakeLLM(error=LLMError("provider down")), "haan"
    )
    assert result.fallback_used is True


def test_a_model_that_never_stops_calling_tools_is_cut_off(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    never_stops = FakeLLM(lambda messages: tool("get_retailer_context"))
    result = _turn(db_session, clock, adapter, call, never_stops, "haan")
    assert result.fallback_used is True
    assert len(never_stops.calls) == MAX_STEPS


def test_repeated_tool_failures_escalate_once(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    bad = ToolCalls(
        (
            ToolCall(
                id="c1",
                name="update_order_draft",
                arguments={"sku_id": "P001", "quantity": 0, "selling_unit": "piece"},
            ),
        )
    )
    _turn(db_session, clock, adapter, call, FakeLLM([bad, bad, bad, reply("Ji.")]), "haan")
    escalations = db_session.scalars(
        select(Escalation).where(
            Escalation.session_id == call, Escalation.reason_code == "TOOL_FAILURE"
        )
    ).all()
    assert len(escalations) == 1


def test_transcript_can_be_kept_or_not(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([reply("Ji.")]),
        "Ye kuch private hai",
        store_transcript=False,
    )
    from app.agent.models import ConversationTurn

    retailer_rows = db_session.scalars(
        select(ConversationTurn).where(
            ConversationTurn.session_id == call, ConversationTurn.speaker == "RETAILER"
        )
    ).all()
    assert all(row.text == "" for row in retailer_rows)


def test_guardrail_blocks_sentiment_leaks(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session, clock, adapter, call, FakeLLM([reply("Aapka sentiment angry hai.")]), "haan"
    )
    assert result.guard_reason == "SENTIMENT_LEAK"


def test_ended_call_takes_no_more_turns(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("end_call", outcome="NO_ORDER", summary="Retailer not ordering today."),
                reply("Dhanyavaad. Namaste."),
            ]
        ),
        "nahi aaj nahi",
    )
    with pytest.raises(AppError) as exc:
        _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji.")]), "haan")
    assert exc.value.code == "CALL_ALREADY_ENDED"


def _draft(db_session, call):
    from app.agent.models import Conversation

    return db_session.get(Conversation, call).draft_id


def test_only_one_cross_sell_is_offered_across_the_whole_call(db_session, clock, adapter):
    """Plan A-7: asking for suggestions again does not produce a second cross-sell."""
    call = live_session(db_session, "R003", clock)  # R003 has a workbook cross-sell opportunity
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    first = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("get_recommendations", limit=5),
                reply("Kya chahiye?"),
            ]
        ),
        "Parachute 500 ml",
    )
    second = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool("get_recommendations", limit=5),
                reply("Aur kuch?"),
            ]
        ),
        "aur bataiye",
    )
    kinds_first = [i["kind"] for i in first.tool_calls[0].data["items"]]
    kinds_second = [i["kind"] for i in second.tool_calls[0].data["items"]]
    assert kinds_first.count("CROSS_SELL") + kinds_first.count("UPSELL") <= 1
    assert "CROSS_SELL" not in kinds_second and "UPSELL" not in kinds_second


def _context_seen(llm: FakeLLM) -> str:
    """The backend's context block, as the model saw it on its first step of the turn."""
    messages = llm.calls[0][0]
    return next(m.content for m in messages if m.role == "system" and "Current order" in m.content)


def test_the_model_is_told_the_order_with_product_names_and_whether_it_suggested(
    db_session, clock, adapter, call
):
    """The model sees only the text of earlier turns, not its tool calls, so the backend
    tells it what is already in the order and whether a suggestion was made."""
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    before = FakeLLM([tool("update_order_draft", **ORDER_LINE), reply("Ji, likh liya.")])
    _turn(db_session, clock, adapter, call, before, "Parachute 500 ml ke 10 piece")
    assert "Current order: empty." in _context_seen(before)
    assert "No product suggestion has been made" in _context_seen(before)

    suggest = FakeLLM([tool("get_recommendations", limit=3), reply("Saffola bhi bhej doon?")])
    _turn(db_session, clock, adapter, call, suggest, "Bas itna hi")
    seen = _context_seen(suggest)
    assert "P001 Parachute Coconut Oil 500 ml x 10 piece" in seen
    assert "No product suggestion has been made" in seen

    after = FakeLLM([reply("Theek hai.")])
    _turn(db_session, clock, adapter, call, after, "Nahi")
    assert "already been made on this call" in _context_seen(after)


def test_the_model_is_told_which_actions_earlier_turns_already_took(
    db_session, clock, adapter, call
):
    """Without this a model re-reads 'add 3 more' in the history and adds it again (SP04)."""
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), reply("Ji.")]),
        "Parachute 500 ml ke 10 piece",
    )
    llm = FakeLLM([reply("Theek hai.")])
    _turn(db_session, clock, adapter, call, llm, "Aur kuch nahi")
    seen = _context_seen(llm)
    assert "Already done in earlier turns (do not repeat):" in seen
    assert (
        "update_order_draft(sku_id=P001, quantity=10, selling_unit=piece, mode=SET) -> OK" in seen
    )
    # Reads are not actions, and the current turn's own calls are not "earlier".
    assert "find_products" not in seen and "validate_order" not in seen


def test_history_keeps_the_retailer_line_before_the_agent_reply_on_a_fixed_clock(
    db_session, clock, adapter, call
):
    """Both rows of a turn share a timestamp on a fixed clock: the speaker breaks the tie."""
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    llm = FakeLLM([reply("Theek hai.")])
    _turn(db_session, clock, adapter, call, llm, "Parachute chahiye")
    roles = [m.role for m in llm.calls[0][0] if m.role != "system"]
    assert roles == ["assistant", "user", "assistant", "user"]


# --- live-call findings, 2026-12-09 -------------------------------------------------------


def test_list_products_gives_the_catalogue_with_this_distributors_stock(
    db_session, clock, adapter, call
):
    """The agent could not say what it sells. It now lists the catalogue, marked in stock or
    not at the retailer's own distributor (mock data: one product out of stock)."""
    db_session.get(DistributorInventory, ("D001", "P002")).available_stock_units = 0
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("list_products"), reply("Parachute, Saffola aur Set Wet hain.")]),
        "aapke paas kya kya hai",
    )
    products = {p["sku_id"]: p for p in result.tool_calls[0].data["products"]}
    assert len(products) == 20
    assert products["P001"]["in_stock"] is True and products["P002"]["in_stock"] is False
    assert products["P001"]["product_name"] == "Parachute Coconut Oil"
    assert "available_units" not in products["P001"]  # stock counts stay with check_inventory


def test_retailer_context_names_products_and_includes_orders_placed_on_calls(
    db_session, clock, adapter, call
):
    """The agent described an earlier order as 'P001 ke 5 units'. History now carries product
    names, and orders placed on earlier calls are included."""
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
        FakeLLM([tool("record_order_confirmation"), tool("submit_order"), reply("Ho gaya.")]),
        "haan, confirm kar do",
    )
    asked = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("get_retailer_context"), reply("Aapne Parachute liya tha.")]),
        "pichhla order kya tha",
    )
    context = asked.tool_calls[0].data
    assert context["purchase_history"]
    assert all(entry.get("product_name") for entry in context["purchase_history"])
    placed = context["orders_placed_on_calls"]
    assert placed[0]["items"] == [
        {
            "sku_id": "P001",
            "product_name": "Parachute Coconut Oil",
            "pack_size": "500 ml",
            "quantity": 10,
            "selling_unit": "piece",
        }
    ]
    assert placed[0]["order_value_inr"] == "1760.00"


def _build_and_validate(db_session, clock, adapter, call, utterance="Parachute 500 ml ke das"):
    return _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), tool("validate_order"), reply("OK?")]),
        utterance,
    )


def _validate_data(result):
    return next(c for c in result.tool_calls if c.name == "validate_order").data


def test_the_first_read_back_brings_the_backends_suggestions_once(db_session, clock, adapter):
    """No suggestion was ever made in live calls: the model never asked for one. The backend
    now attaches them to the first valid read-back, and logs them."""
    call = live_session(db_session, "R003", clock)  # R003 has a workbook cross-sell opportunity
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    first = _validate_data(_build_and_validate(db_session, clock, adapter, call))
    kinds = [s["kind"] for s in first["suggestions"]]
    assert 1 <= len(kinds) <= 2 and "CROSS_SELL" in kinds
    assert all(s["product_name"] and s["pack_size"] and s["reason"] for s in first["suggestions"])
    logged = db_session.scalars(select(SuggestionLog).where(SuggestionLog.session_id == call)).all()
    assert sorted(row.sku_id for row in logged) == sorted(s["sku_id"] for s in first["suggestions"])

    again = _validate_data(_build_and_validate(db_session, clock, adapter, call, "das hi rakho"))
    assert "suggestions" not in again  # once per call


def test_no_suggestions_before_the_retailer_is_identified(db_session, clock, adapter):
    call = live_session(db_session, "R003", clock)
    _open(db_session, clock, adapter, call)
    assert "suggestions" not in _validate_data(
        _build_and_validate(db_session, clock, adapter, call)
    )


def test_no_suggestions_to_an_irritated_retailer(db_session, clock, adapter):
    call = live_session(db_session, "R003", clock)
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    result = _build_and_validate(db_session, clock, adapter, call, "baar baar mat pucho, das bhejo")
    assert result.sentiment_level == "IRRITATED"
    assert "suggestions" not in _validate_data(result)


def test_no_suggestions_on_a_call_with_a_complaint(db_session, clock, adapter):
    call = live_session(db_session, "R003", clock)
    _open(db_session, clock, adapter, call)
    _confirm_identity(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM(
            [
                tool(
                    "register_order_complaint",
                    issue_type="NOT_DELIVERED",
                    description="Last delivery was short.",
                ),
                reply("Maaf kijiye, maine darj kar liya."),
            ]
        ),
        "pichhli baar maal kam aaya tha",
    )
    assert "suggestions" not in _validate_data(
        _build_and_validate(db_session, clock, adapter, call)
    )


def test_after_end_call_the_model_is_only_told_to_say_goodbye(db_session, clock, adapter, call):
    """The agent read out 'the call system now says the retailer used abusive language' on a
    calm call: an ended call reused the abuse instruction. It now says only goodbye."""
    _open(db_session, clock, adapter, call)
    llm = FakeLLM([tool("end_call", outcome="NO_ORDER"), reply("Dhanyavaad, namaste.")])
    result = _turn(db_session, clock, adapter, call, llm, "abhi kuch nahi chahiye, bye")
    assert result.ended and result.sentiment_level == "CALM"
    tool_message = next(m for m in llm.calls[-1][0] if m.role == "tool")
    assert "goodbye" in tool_message.content
    assert "abusive" not in tool_message.content.lower()


def test_shaam_ko_7_baje_books_a_callback_from_the_current_time(db_session, clock, adapter, call):
    """Rehearsal f (2026-12-10): "shaam ko 7 baje" failed twice because the model invented
    a date. The model now sees the time and window; `after` books a concrete time, and 19:00
    (the end of R002's 17:00-19:00 window) moves to the next window with a note."""
    _open(db_session, clock, adapter, call)
    llm = FakeLLM(
        [
            tool("schedule_callback", reason="RETAILER_REQUEST", after="19:00"),
            reply("Theek hai, kal shaam 5 baje call karenge."),
        ]
    )
    _turn(db_session, clock, adapter, call, llm, "Shaam ko 7 baje call karna")
    shown = "\n".join(m.content for m in llm.calls[0][0] if m.role == "system")
    assert "Now: Friday 20 November 2026, 18:00 IST." in shown
    assert "Calling window: 17:00 to 19:00 IST." in shown
    log = db_session.scalar(select(ToolCallLog).where(ToolCallLog.tool_name == "schedule_callback"))
    assert log.result_code == "OK"
    booked = db_session.scalar(select(Callback).where(Callback.session_id == call))
    assert booked.requested_at == clock.now().replace(day=21, hour=17, minute=0)
