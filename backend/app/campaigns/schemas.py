"""Campaign, job, attempt and call-session DTOs (FR-16 outcomes)."""

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class CampaignStatus(StrEnum):
    CREATED = "CREATED"
    RUNNING = "RUNNING"


class JobStatus(StrEnum):
    QUEUED = "QUEUED"  # waiting for its time and a free worker
    CLAIMED = "CLAIMED"  # a worker holds it; nothing dialed yet (safe to requeue on crash)
    DIALING = "DIALING"  # the call is being placed: a crash here means UNKNOWN, never a re-dial
    DONE = "DONE"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"  # the worker died while dialing; an operator must reconcile


class JobType(StrEnum):
    INITIAL = "INITIAL"
    RETRY = "RETRY"
    CALLBACK = "CALLBACK"


class CallOutcome(StrEnum):
    """FR-16 outcomes, plus the two that come from the telephony layer."""

    ANSWERED = "ANSWERED"
    UNANSWERED = "UNANSWERED"
    CALLBACK_REQUESTED = "CALLBACK_REQUESTED"
    ORDER_SUBMITTED = "ORDER_SUBMITTED"
    NO_ORDER = "NO_ORDER"
    COMPLAINT = "COMPLAINT"
    ESCALATED = "ESCALATED"
    WRONG_PERSON = "WRONG_PERSON"
    DO_NOT_CALL = "DO_NOT_CALL"
    DISCONNECTED = "DISCONNECTED"
    FAILED_TO_CONNECT = "FAILED_TO_CONNECT"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"


# Outcomes an agent may record when a conversation ends (the telephony-only ones are excluded).
AGENT_OUTCOMES = frozenset(CallOutcome) - {
    CallOutcome.FAILED_TO_CONNECT,
    CallOutcome.OUTCOME_UNKNOWN,
    CallOutcome.UNANSWERED,
}


class CampaignView(BaseModel):
    model_config = ConfigDict(frozen=True)

    campaign_id: str
    name: str
    status: str
    window_start: datetime
    window_end: datetime
    max_concurrent_calls: int
    window_override: bool
    retailer_ids: list[str]
    job_counts: dict[str, int] = Field(default_factory=dict)


class SkippedRetailer(BaseModel):
    model_config = ConfigDict(frozen=True)

    retailer_id: str
    reasons: list[str]


class StartResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    campaign_id: str
    enqueued: list[str]
    skipped: list[SkippedRetailer]


class SessionView(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_id: str
    attempt_id: str
    campaign_id: str | None
    retailer_id: str
    status: str
    provider_call_id: str | None = None
    outcome: str | None = None
    order_id: str | None = None
    summary: str | None = None
    created_at: datetime
    ended_at: datetime | None = None


class TickReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    dialed: int = 0
    deferred: int = 0
    cancelled: int = 0
    requeued: int = 0
    unknown: int = 0
    details: dict[str, Any] = Field(default_factory=dict)


class CallRecord(BaseModel):
    """One call attempt and its conversation, if it connected (reporting, M14)."""

    model_config = ConfigDict(frozen=True)

    attempt_id: str
    job_id: str
    job_note: str | None  # e.g. BROWSER_CALL, PHONE_CALL for an operator's test call
    campaign_id: str | None
    retailer_id: str
    attempt_no: int
    counts_toward_cap: bool
    attempt_outcome: str | None
    attempt_started_at: datetime
    session_id: str | None = None
    session_status: str | None = None
    outcome: str | None = None
    order_id: str | None = None
    provider_call_id: str | None = None
    session_started_at: datetime | None = None
    session_ended_at: datetime | None = None
