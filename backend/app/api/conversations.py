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

from app.agent.models import Conversation, ConversationTurn, ToolCallLog, turns_newest_first
from app.agent.orchestrator import TurnResult, open_conversation, run_turn
from app.campaigns import service as campaigns
from app.catalogue import service as catalogue
from app.language import service as language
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


@router.get("/{session_id}/state")
def state(session_id: str, request: Request) -> dict[str, Any]:
    """Side panels for the demo: the live order, the sentiment and the recent tool calls."""
    with request.app.state.session_factory() as session:
        conv = session.get(Conversation, session_id)
        if conv is None:
            from app.core.errors import AppError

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
        order = _order_panel(session, draft, session_id)
        return {
            "session_id": session_id,
            "retailer_id": call.retailer_id,
            "outcome": call.outcome,
            "order_id": call.order_id,
            # Empty when transcripts are not stored (STORE_TRANSCRIPT, D-10).
            "turns": [
                {"speaker": t.speaker, "text": t.text, "interrupted": t.interrupted}
                for t in reversed(turns)
            ],
            **order,
            "state": conv.state,
            "sentiment_level": ["CALM", "IRRITATED", "ANGRY", "ABUSIVE"][conv.sentiment_level],
            "selling_paused": conv.selling_paused,
            "ended": conv.ended,
            "language": language.get_language(session, session_id).model_dump(),
            "draft": draft.model_dump(mode="json") if draft else None,
            "tool_calls": [
                {"name": c.tool_name, "code": c.result_code, "latency_ms": c.latency_ms}
                for c in calls
            ],
        }


def _order_panel(session: Session, draft: DraftView | None, session_id: str) -> dict:
    """The order panel: the draft being built, or once it is submitted, the order as placed.
    Values use the distributor billing price, as the order record does (plan D-9)."""
    placed = orders.order_ids_for_call(session, session_id) if draft is None else []
    if placed:
        record = orders.get_order(session, placed[-1])
        return {
            "items": [
                {
                    "sku_id": item.sku_id,
                    "product": f"{item.product_name} {item.pack_size}",
                    "quantity": item.quantity,
                    "selling_unit": item.selling_unit,
                    "line_value_inr": str(item.line_value_inr),
                }
                for item in record.items
            ],
            "order_value_inr": str(record.order_value_inr),
            "order_submitted": True,
        }
    lines = draft.lines if draft else []
    products = catalogue.get_products(session, {line.sku_id for line in lines})
    items, total = [], Decimal(0)
    for line in lines:
        product = products.get(line.sku_id)
        value = Decimal(line.quantity) * product.distributor_billing_price_inr if product else None
        total += value or 0
        items.append(
            {
                "sku_id": line.sku_id,
                "product": f"{product.product_name} {product.pack_size}"
                if product
                else line.sku_id,
                "quantity": line.quantity,
                "selling_unit": line.selling_unit,
                "line_value_inr": str(value) if value is not None else None,
            }
        )
    return {
        "items": items,
        "order_value_inr": str(total) if items else None,
        "order_submitted": False,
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
