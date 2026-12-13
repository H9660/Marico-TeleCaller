"""Conversation tables, owned by the agent module (plan M8, ADR-001, ADR-018, D-10).

`conversations` holds the per-call state the orchestrator needs between turns (NFR-46:
persisted business state, not transient memory). Transcript and tool logs are kept for
audit and tests; the transcript is controlled by STORE_TRANSCRIPTS (D-10).
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, String, Text, case
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Conversation(Base):
    __tablename__ = "conversations"

    session_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    distributor_id: Mapped[str] = mapped_column(String(16))
    state: Mapped[str] = mapped_column(
        String(24)
    )  # LISTENING | PROCESSING | SPEAKING | INTERRUPTED
    sentiment_level: Mapped[int] = mapped_column(Integer, default=0)
    calm_streak: Mapped[int] = mapped_column(Integer, default=0)
    selling_paused: Mapped[bool] = mapped_column(Boolean, default=False)
    apology_given: Mapped[bool] = mapped_column(Boolean, default=False)
    interruptions: Mapped[int] = mapped_column(Integer, default=0)
    refusals: Mapped[dict] = mapped_column(Text, default="{}")  # JSON: SKU -> refusal count
    # JSON: SKU -> the box quantity the retailer asked for whose pieces per box are not yet
    # known. While a SKU is here no order line can be written for it (ADR-007 amendment).
    pending_packs: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")
    # Turns in which the retailer was abusive. The call is closed only when this keeps
    # happening (ADR-018 amendment): one rude line may be banter or meant for someone else.
    abusive_turns: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    upset_at_suggestion: Mapped[bool] = mapped_column(Boolean, default=False)
    abuse_escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    draft_id: Mapped[str | None] = mapped_column(String(32))
    read_back_version: Mapped[int | None] = mapped_column(Integer)
    last_submit_status: Mapped[str | None] = mapped_column(String(16))
    consecutive_tool_failures: Mapped[int] = mapped_column(Integer, default=0)
    consecutive_clarifications: Mapped[int] = mapped_column(Integer, default=0)
    # Consecutive turns answered with the controlled fallback (M12, NFR-44).
    fallback_streak: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    # PENDING until the person confirms they are the retailer; DENIED if they say they are not.
    # History needs CONFIRMED; after DENIED, history and sales tools are refused (plan A-5).
    identity: Mapped[str] = mapped_column(String(16), default="PENDING", server_default="PENDING")
    ended: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ConversationTurn(Base):
    __tablename__ = "conversation_turns"

    turn_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    turn_no: Mapped[int] = mapped_column(Integer)
    speaker: Mapped[str] = mapped_column(String(16))  # RETAILER | AGENT | SYSTEM
    text: Mapped[str] = mapped_column(Text)
    # Voice: the retailer cut this agent turn short; `text` holds only what was heard (ADR-013).
    interrupted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


def turns_newest_first() -> tuple:
    """ORDER BY for conversation turns, newest first. Within one turn the retailer spoke before
    the agent replied. Timestamps can tie (a fixed clock in tests and scenario runs), so the
    speaker breaks the tie: otherwise the model may see its reply before the retailer's line."""
    speaker_rank = case((ConversationTurn.speaker == "RETAILER", 0), else_=1)
    return (
        ConversationTurn.turn_no.desc(),
        speaker_rank.desc(),
        ConversationTurn.created_at.desc(),
    )


class ToolCallLog(Base):
    """Every tool call: name, validated arguments, result code, latency (plan M8 acceptance)."""

    __tablename__ = "tool_call_logs"

    call_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    turn_no: Mapped[int] = mapped_column(Integer)
    tool_name: Mapped[str] = mapped_column(String(48))
    arguments: Mapped[str] = mapped_column(Text)  # validated, JSON
    result_code: Mapped[str] = mapped_column(String(48))
    latency_ms: Mapped[int] = mapped_column(Integer)
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SentimentEvent(Base):
    """A sentiment change. Categories and levels only: never the retailer's words (NFR-50)."""

    __tablename__ = "sentiment_events"

    event_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    turn_no: Mapped[int] = mapped_column(Integer)
    previous_level: Mapped[str] = mapped_column(String(12))
    level: Mapped[str] = mapped_column(String(12))
    source: Mapped[str] = mapped_column(String(16))
    categories: Mapped[str] = mapped_column(String(120))  # comma-separated category names
    phase: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class SuggestionLog(Base):
    """Each suggestion offered, and what the retailer did with it (FR-08)."""

    __tablename__ = "suggestion_logs"

    suggestion_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(32), index=True)
    retailer_id: Mapped[str] = mapped_column(String(16))
    sku_id: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16))
    reason_code: Mapped[str] = mapped_column(String(48))
    status: Mapped[str] = mapped_column(
        String(20)
    )  # OFFERED | ACCEPTED | DECLINED | PAUSED_DECLINED
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
