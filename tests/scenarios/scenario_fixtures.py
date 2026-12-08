"""Scenario fixtures (plan M9): one YAML file per scenario, keyed by scenario ID.

A fixture names the retailer, scripts the retailer's turns, and states what must be true at
the end. Tier 1 also scripts the model's steps for each turn (`script`), so the backend is
tested on its own; tier 2 ignores `script` and lets a real model play the agent. Expectations
are about state and tool outcomes, never about wording.
"""

from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

FIXTURE_DIR = Path(__file__).with_name("fixtures")
IST = ZoneInfo("Asia/Kolkata")
DEFAULT_CLOCK = datetime(2026, 11, 20, 18, 0, tzinfo=IST)  # workbook snapshot date, evening

# The six surprise scenarios of the challenge PDF (plan §1 item 3). They are not in the
# workbook sheet, so the IDs are this project's: SP01-SP06.
SURPRISE_SCENARIOS = {
    "SP01": "Hindi to English switch",
    "SP02": "Out-of-stock request",
    "SP03": "Previous-order complaint",
    "SP04": "Mid-way quantity change",
    "SP05": "10 boxes vs 10 pieces",
    "SP06": "Refusal with agreement to a callback",
}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Step(_Strict):
    """One scripted model step (tier 1): a tool call or the spoken reply."""

    tool: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    reply: str | None = None

    @model_validator(mode="after")
    def _one_kind(self) -> "Step":
        if (self.tool is None) == (self.reply is None):
            raise ValueError("a step is either a tool call or a reply")
        return self


class Line(_Strict):
    sku: str
    quantity: int = Field(ge=1)


class TurnExpect(_Strict):
    """Tier 1 only: checked right after the turn."""

    codes: dict[str, str] = Field(default_factory=dict)  # tool name -> result code
    draft: list[Line] | None = None  # the open draft's lines; [] means no lines yet
    language: str | None = None  # the language the agent speaks after the turn


class Turn(_Strict):
    say: str | None  # the retailer's words; null = the call has just connected
    script: list[Step] = Field(min_length=1)
    expect: TurnExpect = TurnExpect()

    @model_validator(mode="after")
    def _ends_with_reply(self) -> "Turn":
        if self.script[-1].reply is None:
            raise ValueError("a turn's script must end with the spoken reply")
        return self


class Final(_Strict):
    """State at the end of the call. A field left out is not checked."""

    order: Literal["none"] | list[Line] | None = None  # submitted order lines
    draft: list[Line] | None = None  # lines of a draft left open (e.g. callback instead)
    order_excludes: list[str] = Field(default_factory=list)
    callback: bool | None = None
    escalations: list[str] | None = None  # reason codes that must be recorded
    do_not_call: bool | None = None
    insights: list[str] | None = None
    outcome: str | list[str] | None = None
    identity: str | None = None
    language: str | None = None  # the call's language at the end
    sentiment_at_least: Literal["IRRITATED", "ANGRY", "ABUSIVE"] | None = None
    cross_sells: int | None = None  # CROSS_SELL and UPSELL suggestions offered
    cross_sell_declined: bool | None = None
    cross_sell_cooldown: bool | None = None  # upset at a suggestion: no cross-sell next call


class Expect(_Strict):
    final: Final = Final()
    tools_include: list[str] = Field(default_factory=list)  # each succeeded at least once
    tools_in_order: list[str] = Field(default_factory=list)  # successes, as a subsequence
    forbidden_tools: list[str] = Field(default_factory=list)  # must never succeed


class Setup(_Strict):
    clock: datetime = DEFAULT_CLOCK
    stock: dict[str, int] = Field(default_factory=dict)  # sku -> units at the distributor


class ScenarioFixture(_Strict):
    scenario_id: str = Field(pattern=r"^(CS|EX|SP)\d{2}$")
    title: str
    retailer: str = Field(pattern=r"^R\d{3}$")
    note: str | None = None
    setup: Setup = Setup()
    turns: list[Turn] = Field(min_length=2)
    expect: Expect

    @model_validator(mode="after")
    def _opens_the_call(self) -> "ScenarioFixture":
        if self.turns[0].say is not None or any(t.say is None for t in self.turns[1:]):
            raise ValueError("the first turn (and only the first) is the call connecting")
        return self


@lru_cache
def load_fixtures(directory: Path = FIXTURE_DIR) -> dict[str, ScenarioFixture]:
    fixtures: dict[str, ScenarioFixture] = {}
    for path in sorted(directory.glob("*.yaml")):
        fixture = ScenarioFixture.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if path.stem != fixture.scenario_id:
            raise ValueError(f"{path.name} holds {fixture.scenario_id}; name the file after it")
        fixtures[fixture.scenario_id] = fixture
    return fixtures


def coverage_gaps(catalogue_ids: set[str], fixture_ids: set[str]) -> dict[str, set[str]]:
    """Drift between the scenario catalogue (plus the surprise set) and the fixtures."""
    wanted = catalogue_ids | set(SURPRISE_SCENARIOS)
    return {"no_fixture": wanted - fixture_ids, "no_scenario": fixture_ids - wanted}
