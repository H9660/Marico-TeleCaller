"""Project-authored scenarios (ADR-002 amendment, ADR-018)."""

import json

import pytest
from pydantic import ValidationError

from app.ingestion.quality import Severity, build_report
from app.scenarios.catalogue import (
    ProjectScenario,
    ScenarioSource,
    catalogue_rows,
    load_project_scenarios,
)


def test_angry_retailer_scenarios_exist():
    scenarios = {s.scenario_id: s for s in load_project_scenarios()}
    assert set(scenarios) >= {"EX01", "EX02", "EX03"}
    assert all("sentiment" in scenarios[i].tags for i in ("EX01", "EX02", "EX03"))
    assert "cross-sell" in scenarios["EX02"].tags
    assert "ABUSIVE_LANGUAGE" in scenarios["EX03"].pass_criteria


def test_project_ids_never_clash_with_workbook(workbook_data):
    workbook_ids = {s["scenario_id"] for s in workbook_data.call_scenarios}
    assert not workbook_ids & {s.scenario_id for s in load_project_scenarios()}


def test_catalogue_rows_keep_workbook_verbatim_and_tag_sources(workbook_data):
    rows = catalogue_rows(workbook_data.call_scenarios, load_project_scenarios())
    workbook_rows = [r for r in rows if r["source"] == ScenarioSource.WORKBOOK]
    assert len(workbook_rows) == 19
    for row, original in zip(workbook_rows, workbook_data.call_scenarios, strict=True):
        assert {k: row[k] for k in original} == original
    assert {r["scenario_id"] for r in rows if r["source"] == ScenarioSource.PROJECT} >= {
        "EX01",
        "EX02",
        "EX03",
    }


def test_clashing_project_id_is_a_data_quality_error(workbook_data):
    findings = build_report(
        workbook_data,
        cross_sell_values={p["cross_sell_opportunity"] for p in workbook_data.preferences},
        language_names={r["preferred_language"] for r in workbook_data.retailers},
        project_scenario_ids={"CS05", "EX01"},
    )
    clash = [f for f in findings if f.code == "SCENARIO_ID_CLASH"]
    assert len(clash) == 1 and clash[0].severity == Severity.ERROR
    assert "CS05" in clash[0].message


@pytest.mark.parametrize("scenario_id", ["CS20", "EX1", "ex01", "EX001"])
def test_project_ids_must_use_ex_prefix(scenario_id):
    with pytest.raises(ValidationError):
        ProjectScenario(
            scenario_id=scenario_id,
            name="n",
            setup="s",
            expected_behaviour="e",
            pass_criteria="p",
        )


def test_duplicate_project_ids_are_rejected(tmp_path):
    scenario = {
        "scenario_id": "EX01",
        "name": "n",
        "setup": "s",
        "expected_behaviour": "e",
        "pass_criteria": "p",
    }
    path = tmp_path / "scenarios.json"
    path.write_text(json.dumps({"version": 1, "note": "", "scenarios": [scenario, scenario]}))
    with pytest.raises(ValueError, match="duplicate"):
        load_project_scenarios.__wrapped__(path)
