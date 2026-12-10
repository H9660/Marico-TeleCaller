"""M14 acceptance: metrics on a seeded set of calls match hand-computed values, and one call is
traceable from any single ID. Synthetic rows only, inside the rolled-back db_session."""

from datetime import timedelta
from decimal import Decimal

import pytest

from app.agent.models import Conversation, SentimentEvent, SuggestionLog, ToolCallLog
from app.campaigns.models import CallAttempt, CallJob, CallSession, Campaign
from app.core.errors import AppError
from app.followups.models import Escalation
from app.orders import service as orders
from app.orders.adapters import MockOrderAdapter
from app.reporting import service as reporting
from app.reporting.schemas import MetricFilters
from app.voice.models import VoiceTurn

pytestmark = pytest.mark.db
CAMPAIGN = "CMP_REPORT_TEST"


def _campaign(db, clock):
    now = clock.now()
    db.add(
        Campaign(
            campaign_id=CAMPAIGN,
            name="Report test",
            status="RUNNING",
            window_start=now,
            window_end=now + timedelta(hours=8),
            max_concurrent_calls=2,
            window_override=False,
            retailer_ids=["R002", "R003", "R004", "R005"],
            created_at=now,
            started_at=now,
        )
    )
    db.flush()


def _call(db, clock, n, retailer, *, outcome, seconds=None, campaign=CAMPAIGN, attempt="ANSWERED"):
    """One attempt and its session: `seconds` long, ended with `outcome`."""
    start = clock.now() + timedelta(minutes=n)
    job, attempt_id, sid = f"JOB_RPT{n}", f"CALLATT_RPT{n}", f"SESSION_RPT{n}"
    db.add(
        CallJob(
            job_id=job,
            campaign_id=campaign,
            retailer_id=retailer,
            job_type="INITIAL",
            status="DONE",
            not_before=start,
            priority=Decimal(1),
            created_at=start,
            updated_at=start,
        )
    )
    db.flush()
    db.add(
        CallAttempt(
            attempt_id=attempt_id,
            retailer_id=retailer,
            attempt_no=900 + n,
            job_id=job,
            campaign_id=campaign,
            outcome=attempt,
            started_at=start,
        )
    )
    db.flush()
    db.add(
        CallSession(
            session_id=sid,
            attempt_id=attempt_id,
            retailer_id=retailer,
            campaign_id=campaign,
            status="ENDED",
            outcome=outcome,
            created_at=start,
            ended_at=start + timedelta(seconds=seconds) if seconds is not None else start,
        )
    )
    db.flush()
    return sid


def _conversation(db, clock, sid, retailer, *, turns, upset=False, upset_at_suggestion=False):
    db.add(
        Conversation(
            session_id=sid,
            retailer_id=retailer,
            distributor_id="D001",
            state="LISTENING",
            refusals="{}",
            turn_count=turns,
            sentiment_level=2 if upset else 0,
            upset_at_suggestion=upset_at_suggestion,
            ended=True,
            created_at=clock.now(),
            updated_at=clock.now(),
        )
    )
    if upset:
        db.add(
            SentimentEvent(
                event_id=f"SENT_{sid}",
                session_id=sid,
                turn_no=2,
                previous_level="CALM",
                level="ANGRY",
                source="DETERMINISTIC",
                categories="anger",
                phase="DRAFT",
                created_at=clock.now(),
            )
        )
    db.flush()


def _suggest(db, clock, sid, retailer, sku, kind, status):
    db.add(
        SuggestionLog(
            suggestion_id=f"SUG_{sid}_{sku}",
            session_id=sid,
            retailer_id=retailer,
            sku_id=sku,
            kind=kind,
            reason_code="TEST",
            status=status,
            created_at=clock.now(),
            updated_at=clock.now(),
        )
    )
    db.flush()


def _order(db, clock, sid, retailer, lines):
    view = orders.create_draft(db, clock, retailer, call_session_id=sid)
    for sku, qty, unit in lines:
        view = orders.upsert_line(
            db,
            clock,
            view.draft_id,
            sku_id=sku,
            quantity=qty,
            selling_unit=unit,
            expected_version=view.version,
        )
    orders.validate_draft(db, clock, view.draft_id, expected_version=view.version)
    orders.confirm_draft(db, clock, view.draft_id, expected_version=view.version)
    result = orders.submit_draft(
        db,
        clock,
        MockOrderAdapter(),
        view.draft_id,
        expected_version=view.version,
        idempotency_key=f"key-{sid}",
    )
    return result.order


@pytest.fixture
def seeded(db_session, fixed_clock):
    """Four campaign attempts and one browser call outside the campaign:
    1 R002 answered, 120 s, order of 2 lines, one cross-sell ACCEPTED
    2 R003 answered, 60 s, no order, escalated, upset at a suggestion, cross-sell DECLINED
    3 R004 not answered
    4 R005 answered, 180 s, order of 1 line, plus a failed submission
    5 R002 browser call (no campaign), 30 s, no order
    """
    db, clock = db_session, fixed_clock
    _campaign(db, clock)
    s1 = _call(db, clock, 1, "R002", outcome="ORDER_SUBMITTED", seconds=120)
    s2 = _call(db, clock, 2, "R003", outcome="ESCALATED", seconds=60)
    _call(db, clock, 3, "R004", outcome="UNANSWERED", attempt="UNANSWERED")
    s4 = _call(db, clock, 4, "R005", outcome="ORDER_SUBMITTED", seconds=180)
    s5 = _call(db, clock, 5, "R002", outcome="NO_ORDER", seconds=30, campaign=None)
    _conversation(db, clock, s1, "R002", turns=6)
    _conversation(db, clock, s2, "R003", turns=4, upset=True, upset_at_suggestion=True)
    _conversation(db, clock, s4, "R005", turns=5)
    _conversation(db, clock, s5, "R002", turns=2)
    _suggest(db, clock, s1, "R002", "P012", "CROSS_SELL", "ACCEPTED")
    _suggest(db, clock, s1, "R002", "P003", "REPLENISHMENT", "DECLINED")  # not a cross-sell
    _suggest(db, clock, s2, "R003", "P012", "CROSS_SELL", "DECLINED")
    db.add(
        Escalation(
            escalation_id="ESC_RPT2",
            retailer_id="R003",
            session_id=s2,
            reason_code="HUMAN_REQUESTED",
            summary="Asked for a person.",
            status="CREATED",
            created_at=clock.now(),
        )
    )
    first = _order(db, clock, s1, "R002", [("P001", 10, "piece"), ("P003", 2, "piece")])
    second = _order(db, clock, s4, "R005", [("P001", 4, "piece")])
    failed = orders.create_draft(db, clock, "R005", call_session_id=s4)
    failed_row = db.get(orders.OrderDraft, failed.draft_id)
    failed_row.status, failed_row.failure_code = "FAILED", "INSUFFICIENT_STOCK"
    db.add(
        ToolCallLog(
            call_id="TC_RPT1",
            session_id=s1,
            turn_no=3,
            tool_name="submit_order",
            arguments="{}",
            result_code="OK",
            latency_ms=12,
            correlation_id="TRACE_RPT1",
            created_at=clock.now(),
        )
    )
    db.flush()
    return {"s1": s1, "s2": s2, "s4": s4, "first": first, "second": second}


def test_campaign_metrics_match_hand_computed_values(db_session, test_settings, seeded):
    m = reporting.metrics(db_session, test_settings, MetricFilters(campaign_id=CAMPAIGN))
    value = seeded["first"].order_value_inr + seeded["second"].order_value_inr
    assert (m.attempts, m.answered_calls, m.answer_rate) == (4, 3, 0.75)
    assert (m.orders, m.calls_with_order, m.conversion_rate) == (2, 2, 0.6667)
    assert m.order_value_inr == value
    assert m.average_order_value_inr == (value / 2).quantize(Decimal("0.01"))
    assert m.average_skus_per_order == 1.5  # (2 + 1) / 2
    assert (m.cross_sell_offered, m.cross_sell_accepted, m.cross_sell_acceptance_rate) == (
        2,
        1,
        0.5,
    )
    assert (m.escalated_calls, m.escalation_rate) == (1, 0.3333)
    assert m.average_call_seconds == 120.0  # (120 + 60 + 180) / 3
    assert (m.submission_failures, m.calls_with_submission_failure) == (1, 1)
    assert (m.upset_calls, m.upset_rate) == (1, 0.3333)
    assert (m.upset_after_suggestion_calls, m.upset_after_suggestion_rate) == (1, 0.3333)
    assert m.outcomes == {"ORDER_SUBMITTED": 2, "ESCALATED": 1, "UNANSWERED": 1}
    assert m.cost is None  # no rates configured


def test_filters_by_segment_language_and_distributor(db_session, test_settings, seeded):
    from app.retailers.service import retailer_facts

    facts = retailer_facts(db_session, {"R002", "R003", "R004", "R005"})
    segment = facts["R002"].segment
    expected = sum(1 for r in ("R002", "R003", "R004", "R005") if facts[r].segment == segment)
    by_segment = reporting.metrics(
        db_session, test_settings, MetricFilters(campaign_id=CAMPAIGN, segment=segment)
    )
    assert by_segment.attempts == expected
    by_distributor = reporting.metrics(
        db_session,
        test_settings,
        MetricFilters(campaign_id=CAMPAIGN, distributor_id=facts["R002"].distributor_id),
    )
    assert by_distributor.attempts == sum(
        1
        for r in ("R002", "R003", "R004", "R005")
        if facts[r].distributor_id == facts["R002"].distributor_id
    )
    nothing = reporting.metrics(
        db_session, test_settings, MetricFilters(campaign_id=CAMPAIGN, language="Klingon")
    )
    assert (nothing.attempts, nothing.answer_rate, nothing.average_order_value_inr) == (
        0,
        None,
        None,
    )


def test_without_a_campaign_filter_operator_calls_are_included(db_session, test_settings, seeded):
    m = reporting.metrics(db_session, test_settings, MetricFilters())
    assert m.attempts >= 5 and m.outcomes.get("NO_ORDER", 0) >= 1


def _ran_over_voice(db, clock, *session_ids):
    """Voice calls record turn timings (M11); a call without them was a text call."""
    for sid in session_ids:
        db.add(
            VoiceTurn(id=f"VT_{sid}", session_id=sid, transport="BROWSER", created_at=clock.now())
        )
    db.flush()


def test_cost_is_an_estimate_from_configured_rates(db_session, fixed_clock, test_settings, seeded):
    _ran_over_voice(db_session, fixed_clock, seeded["s1"], seeded["s2"], seeded["s4"])
    settings = test_settings.model_copy(
        update={"cost_per_call_minute_inr": 2.0, "cost_per_agent_turn_inr": 0.5}
    )
    m = reporting.metrics(db_session, settings, MetricFilters(campaign_id=CAMPAIGN))
    # 360 s = 6 minutes x 2.00 + (6 + 4 + 5) turns x 0.50 = 12.00 + 7.50
    assert m.cost.estimate is True
    assert (m.cost.call_minutes, m.cost.agent_turns, m.cost.total_inr) == (
        Decimal("6.00"),
        15,
        Decimal("19.50"),
    )
    assert m.cost.per_order_inr == Decimal("9.75")
    assert (m.cost.voice.calls, m.cost.text.calls, m.cost.text.total_inr) == (3, 0, Decimal("0.00"))


def test_cost_is_split_between_voice_and_text_calls(db_session, fixed_clock, test_settings, seeded):
    """Text calls have no speech or telephony: only their turns cost, at the text rate."""
    _ran_over_voice(db_session, fixed_clock, seeded["s1"])  # s2 and s4 were text calls
    settings = test_settings.model_copy(
        update={
            "cost_per_call_minute_inr": 2.0,
            "cost_per_agent_turn_inr": 0.5,
            "cost_per_text_turn_inr": 0.1,
        }
    )
    cost = reporting.metrics(db_session, settings, MetricFilters(campaign_id=CAMPAIGN)).cost
    # voice: s1, 2 minutes x 2.00 + 6 turns x 0.50 = 7.00, one order
    assert (cost.voice.calls, cost.voice.call_minutes, cost.voice.agent_turns) == (
        1,
        Decimal("2.00"),
        6,
    )
    assert (cost.voice.total_inr, cost.voice.orders, cost.voice.per_order_inr) == (
        Decimal("7.00"),
        1,
        Decimal("7.00"),
    )
    # text: s2 and s4, (4 + 5) turns x 0.10 = 0.90; their 4 minutes cost nothing
    assert (cost.text.calls, cost.text.call_minutes, cost.text.agent_turns) == (
        2,
        Decimal("4.00"),
        9,
    )
    assert (cost.text.total_inr, cost.text.orders, cost.text.per_order_inr) == (
        Decimal("0.90"),
        1,
        Decimal("0.90"),
    )
    assert (cost.total_inr, cost.per_order_inr) == (Decimal("7.90"), Decimal("3.95"))
    assert cost.rate_per_text_turn_inr == Decimal("0.1")


def test_only_a_text_rate_still_gives_a_cost(db_session, test_settings, seeded):
    settings = test_settings.model_copy(update={"cost_per_text_turn_inr": 0.1})
    cost = reporting.metrics(db_session, settings, MetricFilters(campaign_id=CAMPAIGN)).cost
    assert cost.total_inr == Decimal("1.50")  # all 15 turns were text
    assert cost.voice.calls == 0 and cost.voice.per_order_inr is None


def test_metrics_cost_the_same_queries_however_many_calls(
    db_session, fixed_clock, test_settings, seeded, count_queries
):
    with count_queries() as small:
        reporting.metrics(db_session, test_settings, MetricFilters(campaign_id=CAMPAIGN))
    for n in range(10, 30):
        sid = _call(db_session, fixed_clock, n, "R005", outcome="NO_ORDER", seconds=10)
        _conversation(db_session, fixed_clock, sid, "R005", turns=1)
    with count_queries() as large:
        reporting.metrics(db_session, test_settings, MetricFilters(campaign_id=CAMPAIGN))
    assert large.n == small.n


@pytest.mark.parametrize("key", ["s1", "attempt", "job", "order", "correlation"])
def test_one_call_is_traceable_from_any_single_id(db_session, fixed_clock, seeded, key):
    ids = {
        "s1": seeded["s1"],
        "attempt": "CALLATT_RPT1",
        "job": "JOB_RPT1",
        "order": seeded["first"].order_id,
        "correlation": "TRACE_RPT1",
    }
    t = reporting.trace(db_session, fixed_clock, ids[key])
    assert t.call.session_id == seeded["s1"] and t.call.campaign_id == CAMPAIGN
    assert t.campaign is not None and t.campaign.campaign_id == CAMPAIGN
    assert t.retailer.retailer_id == "R002"
    assert t.conversation.turns == 6
    assert [o.order_id for o in t.orders] == [seeded["first"].order_id]
    assert [c.name for c in t.tool_calls] == ["submit_order"]
    assert t.correlation_ids == ["TRACE_RPT1"]


def test_a_trace_shows_problems_and_an_unknown_id_is_not_found(db_session, fixed_clock, seeded):
    t = reporting.trace(db_session, fixed_clock, seeded["s4"])
    assert t.submission_problems == ["INSUFFICIENT_STOCK"]
    escalated = reporting.trace(db_session, fixed_clock, seeded["s2"])
    assert escalated.escalations == ["HUMAN_REQUESTED"]
    assert [e.level for e in escalated.sentiment] == ["ANGRY"]
    unanswered = reporting.trace(db_session, fixed_clock, "CALLATT_RPT3")
    assert unanswered.call.attempt_outcome == "UNANSWERED" and unanswered.orders == []
    with pytest.raises(AppError) as exc:
        reporting.trace(db_session, fixed_clock, "SESSION_NOPE")
    assert exc.value.code == "CALL_NOT_FOUND"


def test_cost_rates_read_from_the_environment(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("COST_PER_CALL_MINUTE_INR", "")  # what compose passes when unset
    monkeypatch.setenv("COST_PER_AGENT_TURN_INR", "0.25")
    monkeypatch.setenv("COST_PER_TEXT_TURN_INR", "0.02")
    settings = Settings(_env_file=None)
    assert settings.cost_per_call_minute_inr is None
    assert settings.cost_per_agent_turn_inr == 0.25
    assert settings.cost_per_text_turn_inr == 0.02
