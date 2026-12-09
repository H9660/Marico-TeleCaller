"""Read-only views of the agent's records for reports and call traces (M14).

Other modules read conversations, sentiment, suggestions and tool calls only through here
(module boundaries): DTOs out, never ORM rows. Categories, codes and counts only: no words the
retailer said (NFR-50).
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.models import Conversation, SentimentEvent, SuggestionLog, ToolCallLog

UPSET_LEVELS = frozenset({"IRRITATED", "ANGRY", "ABUSIVE"})
CROSS_SELL_KINDS = frozenset({"CROSS_SELL", "UPSELL"})


class SuggestionFact(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku_id: str
    kind: str  # REPLENISHMENT | SUBSTITUTE | CROSS_SELL | UPSELL
    status: str  # OFFERED | ACCEPTED | DECLINED | PAUSED_DECLINED


class CallFacts(BaseModel):
    """What the conversation on one call amounted to."""

    model_config = ConfigDict(frozen=True)

    session_id: str
    turns: int
    upset: bool  # the retailer was irritated, angry or abusive at some point
    upset_at_suggestion: bool  # upset while a suggestion was on the table (FR-19)
    suggestions: list[SuggestionFact]


class ToolCallFact(BaseModel):
    model_config = ConfigDict(frozen=True)

    turn_no: int
    name: str
    code: str
    latency_ms: int
    correlation_id: str | None
    at: datetime


class SentimentFact(BaseModel):
    model_config = ConfigDict(frozen=True)

    turn_no: int
    previous_level: str
    level: str
    source: str
    categories: str


def call_facts(session: Session, session_ids: set[str]) -> dict[str, CallFacts]:
    """Facts for many calls in three queries, whatever their number. Calls that never opened a
    conversation (unanswered) are absent."""
    if not session_ids:
        return {}
    conversations = session.scalars(
        select(Conversation).where(Conversation.session_id.in_(session_ids))
    ).all()
    upset = set(
        session.scalars(
            select(SentimentEvent.session_id).where(
                SentimentEvent.session_id.in_(session_ids),
                SentimentEvent.level.in_(UPSET_LEVELS),
            )
        )
    )
    suggestions: dict[str, list[SuggestionFact]] = {}
    for row in session.scalars(
        select(SuggestionLog)
        .where(SuggestionLog.session_id.in_(session_ids))
        .order_by(SuggestionLog.created_at)
    ):
        suggestions.setdefault(row.session_id, []).append(
            SuggestionFact(sku_id=row.sku_id, kind=row.kind, status=row.status)
        )
    return {
        c.session_id: CallFacts(
            session_id=c.session_id,
            turns=c.turn_count,
            upset=c.session_id in upset or c.sentiment_level > 0,
            upset_at_suggestion=c.upset_at_suggestion,
            suggestions=suggestions.get(c.session_id, []),
        )
        for c in conversations
    }


def tool_calls(session: Session, session_id: str) -> list[ToolCallFact]:
    rows = session.scalars(
        select(ToolCallLog)
        .where(ToolCallLog.session_id == session_id)
        .order_by(ToolCallLog.turn_no, ToolCallLog.created_at)
    )
    return [
        ToolCallFact(
            turn_no=r.turn_no,
            name=r.tool_name,
            code=r.result_code,
            latency_ms=r.latency_ms,
            correlation_id=r.correlation_id,
            at=r.created_at,
        )
        for r in rows
    ]


def sentiment_events(session: Session, session_id: str) -> list[SentimentFact]:
    rows = session.scalars(
        select(SentimentEvent)
        .where(SentimentEvent.session_id == session_id)
        .order_by(SentimentEvent.turn_no, SentimentEvent.created_at)
    )
    return [
        SentimentFact(
            turn_no=r.turn_no,
            previous_level=r.previous_level,
            level=r.level,
            source=r.source,
            categories=r.categories,
        )
        for r in rows
    ]


def session_of_correlation(session: Session, correlation_id: str) -> str | None:
    """The call a request's correlation ID belongs to, via its tool calls (NFR-38)."""
    return session.scalar(
        select(ToolCallLog.session_id).where(ToolCallLog.correlation_id == correlation_id).limit(1)
    )
