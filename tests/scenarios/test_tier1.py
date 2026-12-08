"""Scenario suite, tier 1 (plan M9): every scenario replayed with a scripted model.

The model's steps come from the fixture, so what is tested is the backend: the state it ends
in, the tool outcomes it returns and the invariants it keeps. Runs in CI.
"""

import pytest
from sqlalchemy import select

from app.scenarios.models import CallScenario
from tests.scenarios.runner import check_expectations, check_invariants, play
from tests.scenarios.scenario_fixtures import SURPRISE_SCENARIOS, coverage_gaps, load_fixtures

pytestmark = pytest.mark.db

FIXTURES = load_fixtures()


def test_every_catalogued_and_surprise_scenario_has_exactly_one_fixture(db_session):
    catalogue = {row.scenario_id: row.name for row in db_session.scalars(select(CallScenario))}
    assert len([i for i in catalogue if i.startswith("CS")]) == 19
    assert coverage_gaps(set(catalogue), set(FIXTURES)) == {
        "no_fixture": set(),
        "no_scenario": set(),
    }
    for scenario_id, fixture in FIXTURES.items():  # titles follow the catalogue verbatim
        expected = catalogue.get(scenario_id) or SURPRISE_SCENARIOS[scenario_id]
        assert fixture.title == expected, scenario_id


@pytest.mark.parametrize("scenario_id", sorted(FIXTURES))
def test_scenario(db_session, scenario_id):
    fixture = FIXTURES[scenario_id]
    played, turn_failures = play(db_session, fixture)
    failures = (
        turn_failures + check_expectations(fixture, played) + check_invariants(db_session, played)
    )
    assert failures == [], f"{scenario_id}: " + "; ".join(failures)
