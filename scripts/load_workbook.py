"""Load the synthetic-data workbook into the database and print the data-quality report.

Usage (from the repo root, with the virtualenv active and migrations applied):
    python scripts/load_workbook.py [path/to/workbook.xlsx] [--check-only]

Exit codes: 0 loaded (or checked) OK, 1 invalid workbook or data-quality errors.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_session_factory  # noqa: E402
from app.ingestion.service import (  # noqa: E402
    DataQualityError,
    check_workbook,
    ingest_workbook,
)
from app.ingestion.workbook import WorkbookValidationError, read_workbook  # noqa: E402

DEFAULT_WORKBOOK = ROOT / "docs" / "Marico_Synthetic_Data.xlsx"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("workbook", nargs="?", type=Path, default=DEFAULT_WORKBOOK)
    parser.add_argument("--check-only", action="store_true", help="report without loading")
    args = parser.parse_args()

    try:
        if args.check_only:
            findings = check_workbook(read_workbook(args.workbook))
            print("\n".join(str(f) for f in findings))
            return 1 if any(f.severity == "error" for f in findings) else 0

        engine = make_engine(get_settings().database_url)
        with make_session_factory(engine)() as session, session.begin():
            result = ingest_workbook(session, args.workbook)
        print("\n".join(str(f) for f in result.findings))
        print(f"\nLoaded: {result.summary}")
        return 0
    except (WorkbookValidationError, DataQualityError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
