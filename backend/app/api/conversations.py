"""HTTP and WebSocket surface for the text channel (plan M8, api_design §6).

Each request is one transaction: the turn is committed only if it finishes. Errors use the
standard envelope (core/errors.py). The retailer is identified by the call session, never by
anything in the request (ADR-003).
"""

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.agent.models import (
    Conversation,
    ConversationTurn,
    SentimentEvent,
    SuggestionLog,
    ToolCallLog,
    turns_newest_first,
)
from app.agent.orchestrator import (
    FALLBACK_REPLIES,
    TurnResult,
    end_on_disconnect,
    open_conversation,
    run_turn,
)
from app.campaigns import service as campaigns
from app.catalogue import service as catalogue
from app.core.errors import AppError
from app.inventory import service as inventory
from app.inventory.schemas import Availability, StockCheck
from app.language import service as language
from app.language.schemas import LanguageEventView
from app.orders import service as orders
from app.orders.schemas import DraftView, OrderRecord

router = APIRouter(prefix="/conversations", tags=["conversations"])
STATE_TURNS = 40  # the live transcript panel shows the most recent turns


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    utterance: str = Field(min_length=1, max_length=1000)


class ToolCallSummary(BaseModel):
    name: str
    ok: bool
    code: str
    latency_ms: int


class TurnResponse(BaseModel):
    reply: str
    fallback_used: bool
    guard_reason: str | None
    state: str
    sentiment_level: str
    selling_paused: bool
    ended: bool
    language: str
    draft: DraftView | None
    submitted_order: OrderRecord | None
    tool_calls: list[ToolCallSummary]


def _response(result: TurnResult) -> TurnResponse:
    return TurnResponse(
        reply=result.reply,
        fallback_used=result.fallback_used,
        guard_reason=result.guard_reason,
        state=result.state,
        sentiment_level=result.sentiment_level,
        selling_paused=result.selling_paused,
        ended=result.ended,
        language=result.language,
        draft=result.draft,
        submitted_order=result.submitted_order,
        tool_calls=[
            ToolCallSummary(name=c.name, ok=c.ok, code=c.code, latency_ms=c.latency_ms)
            for c in result.tool_calls
        ],
    )


def _run(app: Any, session_id: str, utterance: str | None, correlation_id: str | None):
    """One committed transaction for one turn (or the opening turn when utterance is None)."""
    state = app.state
    with state.session_factory() as session, session.begin():
        if utterance is None:
            open_conversation(session, state.clock, session_id)
        result = run_turn(
            session,
            state.clock,
            state.llm,
            state.order_adapter,
            session_id,
            utterance,
            timeout_seconds=state.turn_timeout_seconds,
            correlation_id=correlation_id,
            store_transcript=state.store_transcript,
            classify=state.language_classifier,
            language_follows_model=state.language_follows_model,
        )
    return result


@router.post("/{session_id}/open", response_model=TurnResponse)
async def open_call(session_id: str, request: Request) -> TurnResponse:
    """The call has connected: the agent greets the retailer."""
    result = await run_in_threadpool(
        _run, request.app, session_id, None, request.headers.get("X-Correlation-ID")
    )
    return _response(result)


@router.post("/{session_id}/turns", response_model=TurnResponse)
async def turn(session_id: str, body: TurnRequest, request: Request) -> TurnResponse:
    result = await run_in_threadpool(
        _run, request.app, session_id, body.utterance, request.headers.get("X-Correlation-ID")
    )
    return _response(result)


@router.post("/{session_id}/hangup")
def hang_up(session_id: str, request: Request) -> dict[str, Any]:
    """The operator hung up a text call (M12). Like a dropped voice call: an order still being
    built is cancelled, a confirmed one is kept for submission, the outcome is recorded.
    Idempotent: hanging up an ended call changes nothing."""
    state = request.app.state
    with state.session_factory() as session, session.begin():
        outcome = end_on_disconnect(session, state.clock, session_id)
    return {"session_id": session_id, "outcome": outcome}


@router.get("/{session_id}/state")
def state(session_id: str, request: Request) -> dict[str, Any]:
    """Side panels for the demo: the live order, the sentiment and the recent tool calls."""
    with request.app.state.session_factory() as session:
        conv = session.get(Conversation, session_id)
        if conv is None:
            raise AppError("CONVERSATION_NOT_OPEN", "Open the conversation first.", http_status=404)
        draft = orders.get_draft(session, conv.draft_id) if conv.draft_id else None
        calls = session.scalars(
            select(ToolCallLog)
            .where(ToolCallLog.session_id == session_id)
            .order_by(ToolCallLog.created_at.desc())
            .limit(20)
        ).all()
        turns = session.scalars(
            select(ConversationTurn)
            .where(ConversationTurn.session_id == session_id)
            .order_by(*turns_newest_first())
            .limit(STATE_TURNS)
        ).all()
        call = campaigns.get_session(session, session_id)
        spoken = language.get_language(session, session_id)
        switches = language.list_events(session, session_id)
        return {
            "session_id": session_id,
            "retailer_id": call.retailer_id,
            "outcome": call.outcome,
            "order_id": call.order_id,
            "identity": conv.identity,  # PENDING | CONFIRMED | DENIED
            # Empty when transcripts are not stored (STORE_TRANSCRIPT, D-10).
            "turns": [
                {
                    "turn_no": t.turn_no,
                    "speaker": t.speaker,
                    "text": t.text,
                    "interrupted": t.interrupted,
                    "language": _language_at(t.turn_no, spoken.current, switches),
                    "fallback": t.speaker == "AGENT" and t.text in _FALLBACK_TEXTS,
                }
                for t in reversed(turns)
            ],
            "notes": _notes(session, session_id, switches),
            **_order_panel(session, draft, session_id, conv.distributor_id),
            "state": conv.state,
            "sentiment_level": ["CALM", "IRRITATED", "ANGRY", "ABUSIVE"][conv.sentiment_level],
            "selling_paused": conv.selling_paused,
            "ended": conv.ended,
            "language": spoken.model_dump(),
            "draft": draft.model_dump(mode="json") if draft else None,
            "tool_calls": [
                {"name": c.tool_name, "code": c.result_code, "latency_ms": c.latency_ms}
                for c in calls
            ],
        }


_FALLBACK_TEXTS = frozenset(FALLBACK_REPLIES.values())


def _language_at(turn_no: int, current: str, switches: list[LanguageEventView]) -> str:
    """The language of the call at a turn: the latest switch at or before it."""
    spoken = switches[0].from_language if switches else current
    for event in switches:
        if event.turn_no <= turn_no:
            spoken = event.to_language
    return spoken


def _notes(session: Session, session_id: str, switches: list[LanguageEventView]) -> list[dict]:
    """Events shown between the turns: language switches, selling paused, escalation."""
    notes = [
        {
            "turn_no": e.turn_no,
            "kind": "LANGUAGE",
            "text": f"Language switched: {e.from_language} → {e.to_language}",
        }
        for e in switches
        if e.from_language != e.to_language
    ]
    levels = session.execute(
        select(SentimentEvent.turn_no, SentimentEvent.level)
        .where(SentimentEvent.session_id == session_id)
        .order_by(SentimentEvent.turn_no, SentimentEvent.created_at)
    ).all()
    upset = next(((n, lvl) for n, lvl in levels if lvl in ("IRRITATED", "ANGRY", "ABUSIVE")), None)
    if upset is not None:
        notes.append(
            {
                "turn_no": upset[0],
                "kind": "SELLING_PAUSED",
                "text": f"Selling paused: retailer {upset[1].lower()}",
            }
        )
    escalated = {n for n, lvl in levels if lvl == "ABUSIVE"}
    escalated |= set(
        session.scalars(
            select(ToolCallLog.turn_no).where(
                ToolCallLog.session_id == session_id,
                ToolCallLog.tool_name == "escalate_to_human",
                ToolCallLog.result_code == "OK",
            )
        )
    )
    if escalated:
        notes.append(
            {"turn_no": min(escalated), "kind": "ESCALATED", "text": "Escalated to a human"}
        )
    return sorted(notes, key=lambda n: n["turn_no"])


def _stock_label(check: StockCheck | None, quantity: int | None) -> str:
    """AVAILABLE, LOW, SHORT (less than ordered) or OUT, from the distributor's stock."""
    if check is None or check.availability in (Availability.OUT_OF_STOCK, Availability.NOT_STOCKED):
        return "OUT"
    if quantity is not None and check.available_units < quantity:
        return "SHORT"
    if (check.stock_status or "").lower().startswith("low"):
        return "LOW"
    return "AVAILABLE"


def _order_panel(
    session: Session, draft: DraftView | None, session_id: str, distributor_id: str
) -> dict:
    """The order panel: the draft being built, or once it is submitted, the order as placed,
    with the suggestions still open. Values use the distributor billing price, as the order
    record does (plan D-9)."""
    suggested_skus = list(
        session.scalars(
            select(SuggestionLog.sku_id).where(
                SuggestionLog.session_id == session_id, SuggestionLog.status == "OFFERED"
            )
        )
    )
    placed = orders.order_ids_for_call(session, session_id) if draft is None else []
    if placed:
        record = orders.get_order(session, placed[-1])
        rows = [
            (i.sku_id, i.product_name, i.pack_size, i.quantity, i.selling_unit, i.line_value_inr)
            for i in record.items
        ]
        total: Decimal | None = record.order_value_inr
    else:
        lines = draft.lines if draft else []
        products = catalogue.get_products(session, {line.sku_id for line in lines})
        rows, total = [], Decimal(0)
        for line in lines:
            product = products.get(line.sku_id)
            value = (
                Decimal(line.quantity) * product.distributor_billing_price_inr if product else None
            )
            total += value or 0
            rows.append(
                (
                    line.sku_id,
                    product.product_name if product else line.sku_id,
                    product.pack_size if product else "",
                    line.quantity,
                    line.selling_unit,
                    value,
                )
            )
        total = total if rows else None
    in_order = {row[0] for row in rows}
    suggested_skus = [sku for sku in dict.fromkeys(suggested_skus) if sku not in in_order]
    stock = inventory.get_distributor_stock(session, distributor_id, in_order | set(suggested_skus))
    suggested = catalogue.get_products(session, set(suggested_skus))
    return {
        "items": [
            {
                "sku_id": sku,
                "product": f"{name} {pack}".strip(),
                "product_name": name,
                "pack_size": pack,
                "quantity": quantity,
                "selling_unit": unit,
                "line_value_inr": str(value) if value is not None else None,
                # Stock already allocated to a placed order is not compared again.
                "stock": _stock_label(stock.get(sku), None if placed else quantity),
            }
            for sku, name, pack, quantity, unit, value in rows
        ],
        "suggested": [
            {
                "sku_id": sku,
                "product_name": suggested[sku].product_name,
                "pack_size": suggested[sku].pack_size,
                "stock": _stock_label(stock.get(sku), None),
            }
            for sku in suggested_skus
            if sku in suggested
        ],
        "order_value_inr": str(total) if total is not None else None,
        "order_submitted": bool(placed),
    }


@router.websocket("/{session_id}/ws")
async def chat(websocket: WebSocket, session_id: str) -> None:
    """Text chat: send {"utterance": "..."}, receive the turn result as JSON."""
    await websocket.accept()
    app = websocket.app
    try:
        while True:
            message = await websocket.receive_json()
            utterance = message.get("utterance") if isinstance(message, dict) else None
            if not isinstance(utterance, str) or not 1 <= len(utterance) <= 1000:
                await websocket.send_json({"error": {"code": "INVALID_REQUEST"}})
                continue
            try:
                result = await run_in_threadpool(_run, app, session_id, utterance, None)
            except Exception as exc:  # a business error is reported, the socket stays open
                code = getattr(exc, "code", "INTERNAL_ERROR")
                await websocket.send_json({"error": {"code": code}})
                continue
            await websocket.send_json(_response(result).model_dump(mode="json"))
    except WebSocketDisconnect:
        return
