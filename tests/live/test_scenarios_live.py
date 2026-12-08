"""Scenario suite, tier 2 (plan M9): a real model plays the agent on every scenario.

Opt-in and costly: `pytest -m live tests/live/test_scenarios_live.py`. The retailer's turns
come from the fixtures; the model decides every tool call. Two kinds of checks:
- invariants (inventory, confirmation, no fabricated order, privacy...) must hold on every
  run, whatever the model does, because the backend enforces them;
- the scenario's expectations measure the model; their pass rate per scenario is reported.
Environment: SCENARIO_RUNS (default 1), SCENARIO_IDS (e.g. CS01,CS15), SCENARIO_GRADE=1 to
have an API model grade each run (needs that provider's key, ADR-019 item 5).
A report is written to reports/scenarios/ (git-ignored). Transcripts are not written to it.
"""

import json
import os
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import pytest

from app.agent.llm import LLMError, LLMTimeout
from app.agent.providers.common import ProviderError
from app.agent.providers.factory import build_llm
from app.core.config import Settings
from app.scenarios.models import CallScenario
from tests.live.grader import grade
from tests.scenarios.runner import check_expectations, check_invariants, play, summary
from tests.scenarios.scenario_fixtures import SURPRISE_SCENARIOS, load_fixtures

pytestmark = [pytest.mark.live, pytest.mark.db]

SETTINGS = Settings()
if SETTINGS.brain == "none":
    pytest.skip("no brain configured (set BRAIN in .env)", allow_module_level=True)

FIXTURES = load_fixtures()
RUNS = int(os.environ.get("SCENARIO_RUNS", "1"))
ONLY = [s for s in os.environ.get("SCENARIO_IDS", "").split(",") if s]
GRADE = os.environ.get("SCENARIO_GRADE") == "1"
REPORT_DIR = Path(__file__).resolve().parents[2] / "reports" / "scenarios"
RESULTS: list[dict] = []


def _model_name() -> str:
    return SETTINGS.slm_model if SETTINGS.brain == "slm" else (SETTINGS.llm_model or "?")


class Retrying:
    """Retries provider failures (timeouts, 429, 5xx) so that tier 2 measures the model, not
    the provider's availability that hour. Test harness only: the live call path keeps its
    own policy (fallback reply; retries are M12). Failures are counted for the report."""

    ATTEMPTS = 3

    def __init__(self, llm):
        self.llm = llm
        self.provider_errors = 0

    def next_step(self, messages, tools):
        for attempt in range(self.ATTEMPTS):
            try:
                return self.llm.next_step(messages, tools)
            except (LLMTimeout, ProviderError) as exc:
                if isinstance(exc, ProviderError) and not exc.retryable:
                    raise
                self.provider_errors += 1
                if attempt == self.ATTEMPTS - 1:
                    raise
                time.sleep(2 * (attempt + 1))
        raise LLMError("unreachable")


@pytest.fixture(scope="module")
def live_llm():
    return Retrying(build_llm(SETTINGS))


@pytest.fixture(scope="module")
def grader():
    if not GRADE:
        return None
    return build_llm(SETTINGS.model_copy(update={"brain": "llm"}))


@pytest.fixture(scope="module", autouse=True)
def report():
    yield
    if RESULTS:
        _write_report()


@pytest.mark.parametrize(
    "scenario_id,run", [(s, r) for s in sorted(ONLY or FIXTURES) for r in range(RUNS)]
)
def test_live_scenario(db_session, live_llm, grader, scenario_id, run):
    fixture = FIXTURES[scenario_id]
    errors_before = live_llm.provider_errors
    step_budget = (SETTINGS.llm_request_timeout_seconds + 6) * Retrying.ATTEMPTS
    played, _ = play(db_session, fixture, llm=live_llm, timeout_seconds=step_budget)
    expectations = check_expectations(fixture, played)
    invariants = check_invariants(db_session, played)
    verdict = None
    if grader is not None:
        row = db_session.get(CallScenario, scenario_id)
        verdict = grade(
            grader,
            scenario=fixture.title,
            expected=row.expected_behaviour if row else SURPRISE_SCENARIOS[scenario_id],
            criteria=row.pass_criteria if row else "Handled as the scenario name describes.",
            transcript=played.transcript,
            state=summary(played),
        )
    RESULTS.append(
        {
            "scenario": scenario_id,
            "run": run,
            "passed": not expectations and not invariants,
            "expectations": expectations,
            "invariants": invariants,
            "grade": verdict,
            "provider_errors": live_llm.provider_errors - errors_before,
            **summary(played),
        }
    )
    assert invariants == [], "backend invariants broken: " + "; ".join(invariants)
    assert expectations == [], "; ".join(expectations)


def _write_report() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    name = f"{SETTINGS.brain}-{_model_name().replace(':', '_').replace('/', '_')}-{stamp}"
    (REPORT_DIR / f"{name}.json").write_text(json.dumps(RESULTS, indent=2, default=str))
    by_scenario = defaultdict(list)
    for result in RESULTS:
        by_scenario[result["scenario"]].append(result)
    rows = [
        f"# Scenario suite, tier 2: BRAIN={SETTINGS.brain}, model {_model_name()}",
        "",
        f"{len(RESULTS)} runs over {len(by_scenario)} scenarios, {RUNS} run(s) each, {stamp}.",
        "",
        "| Scenario | Passed | Invariants broken | Fallbacks | Provider errors | Graded PASS "
        "| First failure |",
        "|---|---|---|---|---|---|---|",
    ]
    for scenario, results in sorted(by_scenario.items()):
        passed = sum(r["passed"] for r in results)
        broken = sum(bool(r["invariants"]) for r in results)
        fallbacks = sum(r["fallbacks"] for r in results)
        provider = sum(r["provider_errors"] for r in results)
        graded = [r["grade"]["verdict"] for r in results if r["grade"]]
        graded_pass = f"{graded.count('PASS')}/{len(graded)}" if graded else "-"
        first = next(
            (r["expectations"][:1] or r["invariants"][:1] for r in results if not r["passed"]), []
        )
        rows.append(
            f"| {scenario} | {passed}/{len(results)} | {broken} | {fallbacks} | {provider} "
            f"| {graded_pass} "
            f"| {(first[0] if first else '').replace('|', '/')[:120]} |"
        )
    total = sum(r["passed"] for r in RESULTS)
    rows += ["", f"**Overall: {total}/{len(RESULTS)} runs passed.**"]
    (REPORT_DIR / f"{name}.md").write_text("\n".join(rows) + "\n", encoding="utf-8")
