"""Project-authored scenarios and the combined scenario catalogue."""

import json
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

PROJECT_SCENARIOS_PATH = Path(__file__).with_name("project_scenarios.json")


class ScenarioSource(StrEnum):
    WORKBOOK = "WORKBOOK"
    PROJECT = "PROJECT"


class ProjectScenario(BaseModel):
    scenario_id: str = Field(pattern=r"^EX\d{2}$")
    name: str = Field(min_length=1)
    setup: str = Field(min_length=1)
    expected_behaviour: str = Field(min_length=1)
    pass_criteria: str = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)


class ProjectScenarioFile(BaseModel):
    version: int
    note: str
    scenarios: list[ProjectScenario]


@lru_cache
def load_project_scenarios(path: Path = PROJECT_SCENARIOS_PATH) -> tuple[ProjectScenario, ...]:
    parsed = ProjectScenarioFile.model_validate(json.loads(path.read_text(encoding="utf-8")))
    ids = [s.scenario_id for s in parsed.scenarios]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate project scenario IDs in {path.name}")
    return tuple(parsed.scenarios)


def catalogue_rows(
    workbook_scenarios: list[dict[str, Any]], project_scenarios: tuple[ProjectScenario, ...]
) -> list[dict[str, Any]]:
    """Rows for `call_scenarios`: workbook first (verbatim), then project scenarios."""
    rows = [{**s, "source": ScenarioSource.WORKBOOK.value, "tags": []} for s in workbook_scenarios]
    rows += [{**s.model_dump(), "source": ScenarioSource.PROJECT.value} for s in project_scenarios]
    return rows
