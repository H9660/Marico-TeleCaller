"""Ingestion entry point: parse -> quality report -> load (only if no error findings)."""

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from app.ingestion.loader import LoadSummary, load_reference_data
from app.ingestion.quality import Finding, build_report, has_errors
from app.ingestion.workbook import WorkbookData, read_workbook
from app.language.codes import LANGUAGE_CODES
from app.recommendations.cross_sell import load_cross_sell_map
from app.scenarios.catalogue import load_project_scenarios


class DataQualityError(Exception):
    def __init__(self, findings: list[Finding]) -> None:
        self.findings = findings
        errors = "\n".join(f"  - {f}" for f in findings if f.severity == "error")
        super().__init__(f"workbook has data-quality errors; nothing was loaded:\n{errors}")


@dataclass(frozen=True)
class IngestionResult:
    data: WorkbookData
    findings: list[Finding]
    summary: LoadSummary


def check_workbook(data: WorkbookData) -> list[Finding]:
    return build_report(
        data,
        cross_sell_values=set(load_cross_sell_map().opportunities),
        language_names=set(LANGUAGE_CODES),
        project_scenario_ids={s.scenario_id for s in load_project_scenarios()},
    )


def ingest_workbook(session: Session, path: Path | str) -> IngestionResult:
    """Validate and load the workbook in the session's transaction. The caller commits."""
    data = read_workbook(path)
    findings = check_workbook(data)
    if has_errors(findings):
        raise DataQualityError(findings)
    summary = load_reference_data(session, data, load_project_scenarios())
    return IngestionResult(data=data, findings=findings, summary=summary)
