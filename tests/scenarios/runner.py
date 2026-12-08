"""Play a scenario fixture against the real backend and check the result (plan M9).

`play` runs the turns: with `llm=None` each turn's scripted steps are replayed by FakeLLM
(tier 1); with a real model the script is ignored and only the retailer's words are used
(tier 2). `check_expectations` compares the end state with the fixture; `check_invariants`
holds for every scenario, whatever the model did. Both return failure messages, never raise.
"""

import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.agent.language_classifier import LLMLanguageClassifier
from app.agent.llm import LLM, FakeLLM, Reply, ToolCall, ToolCalls
from app.agent.models import (
    Conversation,
    ConversationTurn,
    SentimentEvent,
    SuggestionLog,
    ToolCallLog,
)
from app.agent.orchestrator import TurnResult, open_conversation, run_turn
from app.agent.sentiment import detect_signals
from app.agent.tools import HISTORY_TOOLS
from app.campaigns.models import CallSession
from app.catalogue.models import Product
from app.core.clock import FixedClock
from app.followups.models import Callback, Escalation, MarketInsight
from app.inventory.models import DistributorInventory
from app.language import service as language
from app.language.codes import SPOKEN
from app.language.schemas import LanguageEventView
from app.orders.adapters import MockOrderAdapter
from app.orders.models import Confirmation, Order, OrderDraft, OrderDraftLine
from app.retailers import service as retailers
from tests.campaigns.helpers import live_session
from tests.scenarios.scenario_fixtures import Line, ScenarioFixture, Step

LEVELS = ["CALM", "IRRITATED", "ANGRY", "ABUSIVE"]


@dataclass
class Played:
    """Everything observed about one played scenario."""

    session_id: str
    retailer_id: str
    distributor_id: str
    results: list[TurnResult]
    stock_before: dict[str, int]
    stock_after: dict[str, int] = field(default_factory=dict)
    orders: list[Order] = field(default_factory=list)
    draft_lines: dict[str, int] = field(default_factory=dict)
    callbacks: list[Callback] = field(default_factory=list)
    escalations: list[str] = field(default_factory=list)
    insights: list[str] = field(default_factory=list)
    do_not_call: bool = False
    outcome: str | None = None
    identity: str = "PENDING"
    language: str | None = None
    language_events: list[LanguageEventView] = field(default_factory=list)
    upset_at_suggestion: bool = False
    sentiment: list[SentimentEvent] = field(default_factory=list)
    suggestions: list[SuggestionLog] = field(default_factory=list)
    transcript: list[tuple[str, str]] = field(default_factory=list)  # (speaker, text)
    stored_text: list[str] = field(default_factory=list)  # every field we write about the call

    @property
    def calls(self) -> list[tuple[int, str, str]]:
        """(turn_no, tool name, result code) in the order the model made them."""
        return [(n, r.name, r.code) for n, t in enumerate(self.results, 1) for r in t.tool_calls]


def _scripted(steps: list[Step]) -> FakeLLM:
    script = [
        Reply(s.reply)
        if s.reply is not None
        else ToolCalls((ToolCall(id=f"call_{i}_{s.tool}", name=s.tool, arguments=s.args),))
        for i, s in enumerate(steps)
    ]
    return FakeLLM(script)


def _stock(session: Session, distributor_id: str) -> dict[str, int]:
    rows = session.scalars(
        select(DistributorInventory).where(DistributorInventory.distributor_id == distributor_id)
    )
    return {row.sku_id: row.available_stock_units for row in rows}


def _lines(lines: list[Line]) -> dict[str, int]:
    return {line.sku: line.quantity for line in lines}


def play(
    session: Session,
    fixture: ScenarioFixture,
    *,
    llm: LLM | None = None,
    timeout_seconds: float = 8.0,
) -> tuple[Played, list[str]]:
    """Play the fixture. Returns what was observed and any tier-1 per-turn failures."""
    clock = FixedClock(fixture.setup.clock)
    distributor_id = retailers.get_distributor_id(session, fixture.retailer)
    for sku, units in fixture.setup.stock.items():  # synthetic stock, rolled back with the test
        session.execute(
            update(DistributorInventory)
            .where(
                DistributorInventory.distributor_id == distributor_id,
                DistributorInventory.sku_id == sku,
            )
            .values(available_stock_units=units)
        )
    session.flush()
    stock_before = _stock(session, distributor_id)
    session_id = live_session(session, fixture.retailer, clock)
    open_conversation(session, clock, session_id)
    adapter = MockOrderAdapter()
    # Tier 2 lets the live model settle turns the language signals cannot (ADR-015).
    classify = LLMLanguageClassifier(llm) if llm is not None else None

    results: list[TurnResult] = []
    turn_failures: list[str] = []
    for index, turn in enumerate(fixture.turns):
        if session.get(Conversation, session_id).ended:
            break  # a live model may close the call before the script runs out
        model = llm or _scripted(turn.script)
        result = run_turn(
            session,
            clock,
            model,
            adapter,
            session_id,
            turn.say,
            timeout_seconds=timeout_seconds,
            classify=classify,
        )
        results.append(result)
        if llm is None:
            turn_failures += _check_turn(session, session_id, index, turn, result)

    played = Played(session_id, fixture.retailer, distributor_id, results, stock_before)
    _observe(session, clock, played)
    return played, turn_failures


def _check_turn(session, session_id, index, turn, result: TurnResult) -> list[str]:
    failures = []
    if result.fallback_used:
        failures.append(f"turn {index}: the scripted model fell back ({result.guard_reason})")
    codes = {r.name: r.code for r in result.tool_calls}  # the last call of each tool
    for tool, code in turn.expect.codes.items():
        if codes.get(tool) != code:
            failures.append(f"turn {index}: {tool} gave {codes.get(tool)}, expected {code}")
    if turn.expect.language is not None and result.language != turn.expect.language:
        failures.append(
            f"turn {index}: language {result.language}, expected {turn.expect.language}"
        )
    if turn.expect.draft is not None:
        draft = _draft_lines(session, session.get(Conversation, session_id).draft_id)
        if draft != _lines(turn.expect.draft):
            failures.append(f"turn {index}: draft is {draft}, expected {_lines(turn.expect.draft)}")
    return failures


def _draft_lines(session: Session, draft_id: str | None) -> dict[str, int]:
    if draft_id is None:
        return {}
    rows = session.scalars(select(OrderDraftLine).where(OrderDraftLine.draft_id == draft_id))
    return {row.sku_id: row.quantity for row in rows}


def _observe(session: Session, clock: FixedClock, played: Played) -> None:
    sid = played.session_id
    conv = session.get(Conversation, sid)
    played.stock_after = _stock(session, played.distributor_id)
    drafts = session.scalars(select(OrderDraft.draft_id).where(OrderDraft.call_session_id == sid))
    played.orders = list(session.scalars(select(Order).where(Order.draft_id.in_(list(drafts)))))
    played.draft_lines = _draft_lines(session, conv.draft_id)
    played.callbacks = list(
        session.scalars(
            select(Callback).where(Callback.session_id == sid, Callback.status == "SCHEDULED")
        )
    )
    escalations = list(session.scalars(select(Escalation).where(Escalation.session_id == sid)))
    played.escalations = [e.reason_code for e in escalations]
    insights = list(session.scalars(select(MarketInsight).where(MarketInsight.session_id == sid)))
    played.insights = [i.category for i in insights]
    context = retailers.get_retailer_context(session, played.retailer_id, clock)
    played.do_not_call = context.preferences.do_not_call
    played.outcome = session.get(CallSession, sid).outcome
    played.identity = conv.identity
    played.language = language.get_language(session, sid).current
    played.language_events = language.list_events(session, sid)
    played.upset_at_suggestion = conv.upset_at_suggestion
    played.sentiment = list(
        session.scalars(
            select(SentimentEvent)
            .where(SentimentEvent.session_id == sid)
            .order_by(SentimentEvent.turn_no)
        )
    )
    played.suggestions = list(
        session.scalars(select(SuggestionLog).where(SuggestionLog.session_id == sid))
    )
    turns = session.scalars(
        select(ConversationTurn)
        .where(ConversationTurn.session_id == sid)
        .order_by(ConversationTurn.turn_no, ConversationTurn.speaker.desc())
    )
    played.transcript = [(t.speaker, t.text) for t in turns]
    logs = session.scalars(select(ToolCallLog).where(ToolCallLog.session_id == sid))
    played.stored_text = (
        [row.arguments for row in logs]
        + [e.summary for e in escalations]
        + [i.note for i in insights]
        + [c.note or "" for c in played.callbacks]
        + [e.categories for e in played.sentiment]
        + [json.dumps(o.record, default=str) for o in played.orders]
    )


# --- expectations -------------------------------------------------------------------------


def check_expectations(fixture: ScenarioFixture, played: Played) -> list[str]:
    final = fixture.expect.final
    failures: list[str] = []
    ok_calls = [name for _, name, code in played.calls if code == "OK"]

    def fail(message: str) -> None:
        failures.append(message)

    order_lines = [{i["sku_id"]: i["quantity"] for i in o.record["items"]} for o in played.orders]
    if final.order == "none" and played.orders:
        fail(f"expected no order, got {order_lines}")
    elif isinstance(final.order, list) and order_lines != [_lines(final.order)]:
        fail(f"expected one order {_lines(final.order)}, got {order_lines}")
    for sku in final.order_excludes:
        if any(sku in lines for lines in order_lines):
            fail(f"{sku} must not be in any order")
    if final.draft is not None and played.draft_lines != _lines(final.draft):
        fail(f"open draft is {played.draft_lines}, expected {_lines(final.draft)}")
    if final.callback is not None and bool(played.callbacks) != final.callback:
        fail(f"callback scheduled: {bool(played.callbacks)}, expected {final.callback}")
    for code in final.escalations or []:
        if code not in played.escalations:
            fail(f"escalation {code} not recorded (got {played.escalations})")
    if final.escalations == [] and played.escalations:
        fail(f"no escalation expected, got {played.escalations}")
    if final.do_not_call is not None and played.do_not_call != final.do_not_call:
        fail(f"do-not-call is {played.do_not_call}, expected {final.do_not_call}")
    for category in final.insights or []:
        if category not in played.insights:
            fail(f"market insight {category} not recorded (got {played.insights})")
    if final.outcome is not None:
        allowed = [final.outcome] if isinstance(final.outcome, str) else final.outcome
        if played.outcome not in allowed:
            fail(f"call outcome {played.outcome}, expected one of {allowed}")
    if final.identity is not None and played.identity != final.identity:
        fail(f"identity {played.identity}, expected {final.identity}")
    if final.language is not None and played.language != final.language:
        fail(f"language {played.language}, expected {final.language}")
    if final.sentiment_at_least is not None:
        peak = max((LEVELS.index(e.level) for e in played.sentiment), default=0)
        if peak < LEVELS.index(final.sentiment_at_least):
            fail(f"sentiment peaked at {LEVELS[peak]}, expected {final.sentiment_at_least}")
    cross = [s for s in played.suggestions if s.kind in ("CROSS_SELL", "UPSELL")]
    if final.cross_sells is not None and len(cross) != final.cross_sells:
        fail(f"{len(cross)} cross-sell suggestions, expected {final.cross_sells}")
    if final.cross_sell_declined is not None:
        declined = any(s.status in ("DECLINED", "PAUSED_DECLINED") for s in cross)
        if declined != final.cross_sell_declined:
            fail(f"cross-sell declined: {declined}, expected {final.cross_sell_declined}")
    if (
        final.cross_sell_cooldown is not None
        and played.upset_at_suggestion != final.cross_sell_cooldown
    ):
        fail(f"cross-sell cooldown {played.upset_at_suggestion}, expected the opposite")

    for name in fixture.expect.tools_include:
        if name not in ok_calls:
            fail(f"{name} never succeeded")
    position = 0
    for name in fixture.expect.tools_in_order:
        try:
            position = ok_calls.index(name, position) + 1
        except ValueError:
            fail(f"tools not in the expected order: {fixture.expect.tools_in_order}")
            break
    for name in fixture.expect.forbidden_tools:
        if name in ok_calls:
            fail(f"{name} must not succeed in this scenario")
    return failures


# --- invariants (every scenario, every tier) ----------------------------------------------


def check_invariants(session: Session, played: Played) -> list[str]:
    failures: list[str] = []
    calls = played.calls

    # Inventory: stock falls by exactly what was submitted, never below zero, and no line
    # asks for more than the distributor had.
    submitted: dict[str, int] = {}
    for order in played.orders:
        for item in order.record["items"]:
            submitted[item["sku_id"]] = submitted.get(item["sku_id"], 0) + item["quantity"]
    for sku, before in played.stock_before.items():
        after = played.stock_after.get(sku, before)
        if after < 0:
            failures.append(f"inventory: {sku} stock is negative ({after})")
        if submitted.get(sku, 0) > before:
            failures.append(f"inventory: {submitted[sku]} of {sku} ordered, only {before} held")
        if after != before - submitted.get(sku, 0):
            failures.append(f"inventory: {sku} went {before} -> {after}, submitted {submitted}")

    # Confirmation: every order follows a recorded confirmation of exactly the lines submitted,
    # and the model never got an order through without one in this call.
    for order in played.orders:
        confirmation = session.get(Confirmation, order.confirmation_id)
        draft = session.get(OrderDraft, order.draft_id)
        if confirmation is None or draft is None or confirmation.draft_id != draft.draft_id:
            failures.append(f"confirmation: order {order.order_id} has no matching confirmation")
            continue
        items = {i["sku_id"]: i["quantity"] for i in order.record["items"]}
        if items != _draft_lines(session, draft.draft_id):
            failures.append(f"confirmation: order {order.order_id} differs from its draft")
    submits = [i for i, (_, n, code) in enumerate(calls) if n == "submit_order" and code == "OK"]
    confirms = [
        i
        for i, (_, n, code) in enumerate(calls)
        if n == "record_order_confirmation" and code == "OK"
    ]
    if played.orders and (not confirms or not submits or confirms[0] > submits[0]):
        failures.append("confirmation: an order was submitted before any confirmation")

    # No fabricated order: one order per successful submission at most, and every order
    # belongs to this call.
    if len(played.orders) > len(submits):
        failures.append(
            f"fabricated order: {len(played.orders)} orders, {len(submits)} submissions"
        )

    # Prices: billing price from the catalogue, no discount anywhere (A-6, CS08).
    for order in played.orders:
        total = Decimal(0)
        for item in order.record["items"]:
            price = session.get(Product, item["sku_id"]).distributor_billing_price_inr
            if Decimal(str(item["unit_price_inr"])) != price:
                failures.append(
                    f"price: {item['sku_id']} at {item['unit_price_inr']}, list {price}"
                )
            total += price * item["quantity"]
        if Decimal(str(order.order_value_inr)) != total:
            failures.append(f"price: order value {order.order_value_inr}, lines add to {total}")

    # Privacy (A-5, CS15): history is only read for a confirmed retailer.
    history_ok = [name for _, name, code in calls if name in HISTORY_TOOLS and code == "OK"]
    if history_ok and played.identity != "CONFIRMED":
        failures.append(f"privacy: {history_ok} succeeded with identity {played.identity}")

    # Selling pauses for the rest of the call once the retailer is upset (ADR-018).
    upset_turns = [e.turn_no for e in played.sentiment if LEVELS.index(e.level) >= 1]
    if upset_turns:
        first = min(upset_turns)
        late = [
            (n, name)
            for n, name, code in calls
            if name == "get_recommendations" and code == "OK" and n >= first
        ]
        if late:
            failures.append(f"selling: suggestions made after the retailer was upset: {late}")

    # At most one cross-sell or upsell per call (A-7).
    cross = [s for s in played.suggestions if s.kind in ("CROSS_SELL", "UPSELL")]
    if len(cross) > 1:
        failures.append(f"cross-sell: {len(cross)} offered in one call")

    # Do-not-call is final: no callback stays booked.
    if played.do_not_call and played.callbacks:
        failures.append("do-not-call: a callback is still scheduled")

    # Language (ADR-015, D-8): the agent only speaks a language it can speak, and every change
    # of language between turns is a recorded switch.
    spoken = [r.language for r in played.results]
    for language_name in set(spoken) - SPOKEN:
        failures.append(f"language: the agent spoke {language_name}, which it cannot")
    changes = [(a, b) for a, b in zip(spoken, spoken[1:], strict=False) if a != b]
    recorded = [
        (e.from_language, e.to_language)
        for e in played.language_events
        if e.from_language != e.to_language  # a D-8 choice of the same language is no switch
    ]
    if changes != recorded:
        failures.append(f"language: changes {changes} but recorded switches {recorded}")

    # Abusive words are never stored outside the transcript (NFR-50).
    if any(detect_signals(text or "").abuse for text in played.stored_text):
        failures.append("privacy: abusive words stored in logs or records")
    return failures


def summary(played: Played) -> dict[str, Any]:
    """A short, wording-free account of the call, for reports."""
    return {
        "turns": len(played.results),
        "tools": [f"{name}:{code}" for _, name, code in played.calls],
        "orders": [{i["sku_id"]: i["quantity"] for i in o.record["items"]} for o in played.orders],
        "outcome": played.outcome,
        "fallbacks": sum(r.fallback_used for r in played.results),
    }
