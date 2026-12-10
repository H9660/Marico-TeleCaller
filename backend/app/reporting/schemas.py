"""Report DTOs (M14, FR-18)."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict

from app.agent.service import CallFacts, SentimentFact, ToolCallFact
from app.campaigns.schemas import CallRecord, CampaignView
from app.language.schemas import LanguageEventView
from app.orders.schemas import OrderRecord
from app.retailers.schemas import RetailerFacts
from app.voice.service import VoiceTiming


class MetricFilters(BaseModel):
    model_config = ConfigDict(frozen=True)

    campaign_id: str | None = None
    segment: str | None = None
    language: str | None = None  # the retailer's preferred language (workbook)
    distributor_id: str | None = None


class ChannelCost(BaseModel):
    """The cost of the voice calls or of the text calls in a report."""

    model_config = ConfigDict(frozen=True)

    calls: int
    orders: int
    total_inr: Decimal
    per_order_inr: Decimal | None
    call_minutes: Decimal
    agent_turns: int


class CostEstimate(BaseModel):
    """From configured rates: an estimate, not a bill. The top-level figures are the sum of
    `voice` (minutes and turns at the voice rates) and `text` (turns at the text rate)."""

    model_config = ConfigDict(frozen=True)

    estimate: bool = True
    total_inr: Decimal
    per_order_inr: Decimal | None
    call_minutes: Decimal
    agent_turns: int
    rate_per_minute_inr: Decimal | None
    rate_per_turn_inr: Decimal | None
    rate_per_text_turn_inr: Decimal | None
    voice: ChannelCost
    text: ChannelCost


class Metrics(BaseModel):
    """Definitions in docs/api_design.md (reports). Rates are null when their denominator is 0."""

    model_config = ConfigDict(frozen=True)

    filters: MetricFilters
    attempts: int
    answered_calls: int
    answer_rate: float | None
    orders: int
    calls_with_order: int
    conversion_rate: float | None
    order_value_inr: Decimal
    average_order_value_inr: Decimal | None
    average_skus_per_order: float | None
    cross_sell_offered: int
    cross_sell_accepted: int
    cross_sell_acceptance_rate: float | None
    escalated_calls: int
    escalation_rate: float | None
    average_call_seconds: float | None
    submission_failures: int
    calls_with_submission_failure: int
    upset_calls: int
    upset_rate: float | None
    upset_after_suggestion_calls: int
    upset_after_suggestion_rate: float | None
    outcomes: dict[str, int]
    cost: CostEstimate | None


class CallTrace(BaseModel):
    """One call end to end, from any of its IDs (NFR-38)."""

    model_config = ConfigDict(frozen=True)

    looked_up: str
    call: CallRecord
    campaign: CampaignView | None
    retailer: RetailerFacts | None
    conversation: CallFacts | None
    tool_calls: list[ToolCallFact]
    sentiment: list[SentimentFact]
    language_events: list[LanguageEventView]
    escalations: list[str]
    callbacks: list[str]
    orders: list[OrderRecord]
    submission_problems: list[str]
    voice_turns: list[VoiceTiming]
    correlation_ids: list[str]
    traced_at: datetime
