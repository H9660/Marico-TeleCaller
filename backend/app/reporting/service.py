"""Reports (M14, FR-18): campaign metrics and the trace of one call.

Reads only through the other modules' services (module boundaries): call records from
campaigns, retailer facts from retailers, orders from orders, escalations and callbacks from
followups, conversation facts and tool calls from the agent. Every service is asked once for
the whole set of calls, so a report costs the same few queries however many calls it covers.

Definitions (also in docs/api_design.md):
- an attempt is answered when it opened a conversation that the phone network did not end as
  unanswered, failed or unknown;
- conversion: answered calls with at least one order;
- cross-sell: suggestions of kind CROSS_SELL or UPSELL, and how many the retailer accepted;
- upset: the retailer was irritated, angry or abusive at some point;
- duration: from the session opening to its end, answered and ended calls only;
- cost: configured per-minute and per-turn rates, labelled as an estimate.
"""

from collections import Counter
from decimal import Decimal

from sqlalchemy.orm import Session

from app.agent import service as agent
from app.campaigns import service as campaigns
from app.campaigns.schemas import CallRecord
from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError
from app.followups import service as followups
from app.language import service as language
from app.orders import service as orders
from app.reporting.schemas import CallTrace, CostEstimate, MetricFilters, Metrics
from app.retailers import service as retailers
from app.voice import service as voice

NOT_CONNECTED = frozenset({"UNANSWERED", "FAILED_TO_CONNECT", "OUTCOME_UNKNOWN"})
CENTS = Decimal("0.01")


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def answered(record: CallRecord) -> bool:
    return record.session_id is not None and record.attempt_outcome not in NOT_CONNECTED


def _filtered(session: Session, filters: MetricFilters) -> list[CallRecord]:
    records = campaigns.call_records(session, campaign_id=filters.campaign_id)
    if not (filters.segment or filters.language or filters.distributor_id):
        return records
    facts = retailers.retailer_facts(session, {r.retailer_id for r in records})

    def keep(record: CallRecord) -> bool:
        fact = facts.get(record.retailer_id)
        return fact is not None and (
            (not filters.segment or fact.segment == filters.segment)
            and (not filters.language or fact.preferred_language == filters.language)
            and (not filters.distributor_id or fact.distributor_id == filters.distributor_id)
        )

    return [r for r in records if keep(r)]


def _seconds(record: CallRecord) -> float | None:
    if record.session_started_at is None or record.session_ended_at is None:
        return None
    return max((record.session_ended_at - record.session_started_at).total_seconds(), 0.0)


def _cost(settings: Settings, seconds: float, turns: int, order_count: int) -> CostEstimate | None:
    per_minute, per_turn = settings.cost_per_call_minute_inr, settings.cost_per_agent_turn_inr
    if per_minute is None and per_turn is None:
        return None
    minutes = Decimal(str(seconds)) / 60
    total = minutes * Decimal(str(per_minute or 0)) + turns * Decimal(str(per_turn or 0))
    return CostEstimate(
        total_inr=total.quantize(CENTS),
        per_order_inr=(total / order_count).quantize(CENTS) if order_count else None,
        call_minutes=minutes.quantize(CENTS),
        agent_turns=turns,
        rate_per_minute_inr=Decimal(str(per_minute)) if per_minute is not None else None,
        rate_per_turn_inr=Decimal(str(per_turn)) if per_turn is not None else None,
    )


def metrics(session: Session, settings: Settings, filters: MetricFilters) -> Metrics:
    records = _filtered(session, filters)
    calls = [r for r in records if answered(r)]
    ids = {r.session_id for r in calls}

    placed = orders.orders_by_call(session, ids)
    problems = orders.submission_problems_by_call(session, ids)
    escalations = followups.escalations_by_call(session, ids)
    facts = agent.call_facts(session, ids)

    all_orders = [o for sid in ids for o in placed.get(sid, [])]
    value = sum((o.order_value_inr for o in all_orders), Decimal(0))
    suggestions = [s for f in facts.values() for s in f.suggestions]
    cross = [s for s in suggestions if s.kind in agent.CROSS_SELL_KINDS]
    accepted = sum(s.status == "ACCEPTED" for s in cross)
    durations = [d for d in (_seconds(r) for r in calls) if d is not None]
    turns = sum(f.turns for f in facts.values())

    return Metrics(
        filters=filters,
        attempts=len(records),
        answered_calls=len(calls),
        answer_rate=_rate(len(calls), len(records)),
        orders=len(all_orders),
        calls_with_order=sum(1 for sid in ids if placed.get(sid)),
        conversion_rate=_rate(sum(1 for sid in ids if placed.get(sid)), len(calls)),
        order_value_inr=value.quantize(CENTS),
        average_order_value_inr=(value / len(all_orders)).quantize(CENTS) if all_orders else None,
        average_skus_per_order=(
            round(sum(len(o.items) for o in all_orders) / len(all_orders), 2)
            if all_orders
            else None
        ),
        cross_sell_offered=len(cross),
        cross_sell_accepted=accepted,
        cross_sell_acceptance_rate=_rate(accepted, len(cross)),
        escalated_calls=sum(1 for sid in ids if escalations.get(sid)),
        escalation_rate=_rate(sum(1 for sid in ids if escalations.get(sid)), len(calls)),
        average_call_seconds=round(sum(durations) / len(durations), 1) if durations else None,
        submission_failures=sum(len(v) for v in problems.values()),
        calls_with_submission_failure=len(problems),
        upset_calls=sum(f.upset for f in facts.values()),
        upset_rate=_rate(sum(f.upset for f in facts.values()), len(calls)),
        upset_after_suggestion_calls=sum(f.upset_at_suggestion for f in facts.values()),
        upset_after_suggestion_rate=_rate(
            sum(f.upset_at_suggestion for f in facts.values()), len(calls)
        ),
        outcomes=dict(Counter(r.outcome or r.attempt_outcome or "IN_PROGRESS" for r in records)),
        cost=_cost(settings, sum(durations), turns, len(all_orders)),
    )


def _find(session: Session, any_id: str) -> CallRecord | None:
    record = campaigns.find_call(session, any_id)
    if record is not None:
        return record
    if any_id.startswith("ORD_"):
        try:
            call_id = orders.get_order(session, any_id).call_session_id
        except AppError:
            return None
        return campaigns.find_call(session, call_id) if call_id else None
    call_id = agent.session_of_correlation(session, any_id)
    return campaigns.find_call(session, call_id) if call_id else None


def trace(session: Session, clock: Clock, any_id: str) -> CallTrace:
    """Everything about one call from a session, attempt, job, provider call, order or
    correlation ID. CALL_NOT_FOUND (404) if the ID belongs to no call."""
    record = _find(session, any_id.strip())
    if record is None:
        raise AppError("CALL_NOT_FOUND", "No call matches that ID.", http_status=404)
    sid = record.session_id
    ids = {sid} if sid else set()
    calls = agent.tool_calls(session, sid) if sid else []
    return CallTrace(
        looked_up=any_id,
        call=record,
        campaign=(
            campaigns.get_campaign(session, record.campaign_id) if record.campaign_id else None
        ),
        retailer=retailers.retailer_facts(session, {record.retailer_id}).get(record.retailer_id),
        conversation=agent.call_facts(session, ids).get(sid) if sid else None,
        tool_calls=calls,
        sentiment=agent.sentiment_events(session, sid) if sid else [],
        language_events=language.list_events(session, sid) if sid else [],
        escalations=followups.escalations_by_call(session, ids).get(sid, []) if sid else [],
        callbacks=followups.callbacks_by_call(session, ids).get(sid, []) if sid else [],
        orders=orders.orders_by_call(session, ids).get(sid, []) if sid else [],
        submission_problems=(
            orders.submission_problems_by_call(session, ids).get(sid, []) if sid else []
        ),
        voice_turns=voice.turn_timings(session, sid) if sid else [],
        correlation_ids=sorted({c.correlation_id for c in calls if c.correlation_id}),
        traced_at=clock.now(),
    )
