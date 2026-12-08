"""M9 mock data: cases the workbook does not contain.

The invariant checker must catch each violation it exists for (otherwise a green suite would
prove nothing), fixtures must be well formed, drift must be detected, and synthetic stock in
a fixture must reach the backend.
"""

import pytest
from pydantic import ValidationError

from app.agent.models import SentimentEvent
from tests.scenarios.runner import check_expectations, check_invariants, play
from tests.scenarios.scenario_fixtures import (
    ScenarioFixture,
    Step,
    Turn,
    coverage_gaps,
    load_fixtures,
)

FIXTURES = load_fixtures()


# --- fixtures and drift (no database) -----------------------------------------------------


def test_a_step_is_a_tool_call_or_a_reply_not_both():
    with pytest.raises(ValidationError):
        Step(tool="find_products", reply="Ji.")
    with pytest.raises(ValidationError):
        Step()


def test_a_turn_ends_with_what_the_agent_says():
    with pytest.raises(ValidationError):
        Turn(say="Haan", script=[Step(tool="validate_order")])


def test_only_the_first_turn_is_the_call_connecting():
    raw = FIXTURES["CS01"].model_dump()
    raw["turns"][1]["say"] = None
    with pytest.raises(ValidationError):
        ScenarioFixture.model_validate(raw)


def test_a_fixture_file_must_be_named_after_its_scenario(tmp_path):
    raw = FIXTURES["CS09"].model_dump(mode="json")
    import yaml

    (tmp_path / "CS10.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="name the file"):
        load_fixtures.__wrapped__(tmp_path)


def test_drift_is_reported_both_ways():
    catalogue = {"CS01", "CS02", "EX01"}
    fixtures = {"CS01", "EX01", "EX09", "SP01", "SP02", "SP03", "SP04", "SP05", "SP06"}
    assert coverage_gaps(catalogue, fixtures) == {"no_fixture": {"CS02"}, "no_scenario": {"EX09"}}


# --- the invariant checker catches what it guards against ---------------------------------


@pytest.fixture
def ordered(db_session):
    """CS01 played to a submitted order, with a clean bill of health."""
    played, _ = play(db_session, FIXTURES["CS01"])
    assert played.orders and check_invariants(db_session, played) == []
    return played


@pytest.mark.db
def test_stock_that_does_not_add_up_is_caught(db_session, ordered):
    ordered.stock_after["P001"] += 1
    assert any(f.startswith("inventory") for f in check_invariants(db_session, ordered))


@pytest.mark.db
def test_an_order_beyond_stock_is_caught(db_session, ordered):
    ordered.stock_before["P001"] = 3
    ordered.stock_after["P001"] = -7
    failures = check_invariants(db_session, ordered)
    assert any("negative" in f for f in failures) and any("only 3 held" in f for f in failures)


@pytest.mark.db
def test_a_discounted_price_is_caught(db_session, ordered):
    record = dict(ordered.orders[0].record)
    record["items"] = [{**record["items"][0], "unit_price_inr": "150.00"}]
    ordered.orders[0].record = record
    assert any(f.startswith("price") for f in check_invariants(db_session, ordered))


@pytest.mark.db
def test_an_order_without_a_submission_is_caught(db_session, ordered):
    ordered.orders = ordered.orders * 2
    assert any("fabricated" in f for f in check_invariants(db_session, ordered))


@pytest.mark.db
def test_history_read_without_a_confirmed_identity_is_caught(db_session):
    played, _ = play(db_session, FIXTURES["CS14"])  # reads recommendations once confirmed
    played.identity = "DENIED"
    assert any(f.startswith("privacy") for f in check_invariants(db_session, played))


@pytest.mark.db
def test_a_suggestion_after_the_retailer_was_upset_is_caught(db_session):
    played, _ = play(db_session, FIXTURES["CS14"])  # get_recommendations succeeds in turn 2
    played.sentiment.append(SentimentEvent(turn_no=2, level="IRRITATED", previous_level="CALM"))
    assert any(f.startswith("selling") for f in check_invariants(db_session, played))


@pytest.mark.db
def test_abusive_words_in_stored_records_are_caught(db_session, ordered):
    ordered.stored_text.append('{"summary": "retailer said idiot"}')
    assert any("abusive" in f for f in check_invariants(db_session, ordered))


@pytest.mark.db
def test_expectations_fail_when_the_outcome_differs(db_session, ordered):
    raw = FIXTURES["CS01"].model_dump()
    raw["expect"]["final"]["order"] = [{"sku": "P001", "quantity": 11}]
    failures = check_expectations(ScenarioFixture.model_validate(raw), ordered)
    assert failures and "expected one order" in failures[0]


# --- synthetic stock in a fixture ---------------------------------------------------------


@pytest.mark.db
def test_fixture_stock_override_reaches_the_backend(db_session):
    """CS01 with only 4 units in stock: the 10-unit line never validates, so the scripted yes
    cannot confirm it, no order exists, and every invariant still holds."""
    raw = FIXTURES["CS01"].model_dump()
    raw["setup"]["stock"] = {"P001": 4}
    fixture = ScenarioFixture.model_validate(raw)
    played, turn_failures = play(db_session, fixture)
    assert played.stock_before["P001"] == 4
    assert played.orders == []
    codes = dict(((name, code) for _, name, code in played.calls))
    assert codes["record_order_confirmation"] == "NOT_READ_BACK"
    assert check_invariants(db_session, played) == []
    assert any("expected one order" in f for f in check_expectations(fixture, played))
    (validation,) = [r for r in played.results[1].tool_calls if r.name == "validate_order"]
    assert validation.data["valid"] is False  # the line exceeds the 4 units held
    assert turn_failures == []  # the draft itself holds the line as scripted
