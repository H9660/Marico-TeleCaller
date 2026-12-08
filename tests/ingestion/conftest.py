import copy
from pathlib import Path

import pytest
from openpyxl import Workbook

from app.ingestion.workbook import SPECS, WorkbookData, read_workbook

WORKBOOK_PATH = Path(__file__).resolve().parents[2] / "docs" / "Marico_Synthetic_Data.xlsx"


@pytest.fixture(scope="session")
def _parsed_workbook() -> WorkbookData:
    return read_workbook(WORKBOOK_PATH)


@pytest.fixture
def workbook_data(_parsed_workbook: WorkbookData) -> WorkbookData:
    """A fresh copy of the real workbook data, safe for a test to mutate."""
    return copy.deepcopy(_parsed_workbook)


# A minimal valid row per sheet, in SPECS column order.
MINIMAL_ROWS = {
    "Retailer_Master": [
        (
            "R001",
            "Test Store",
            "Jaipur",
            "Rajasthan",
            "Hindi",
            "Kirana",
            "Low",
            "D001",
            "TEST-0001",
            1000,
        ),
    ],
    "Product_Master": [
        (
            "P001",
            "Parachute",
            "Parachute Coconut Oil",
            "500 ml",
            "Coconut oil",
            220,
            176,
            "piece",
            1,
        ),
    ],
    "Purchase_History": [("T00001", "R001", "P001", "2026-11-11", 6, 3, 6, 9)],
    "Distributor_Inventory": [("D001", "P001", 10, "Available", "2026-11-20")],
    "Retailer_Preferences": [
        (
            "R001",
            "15:00-17:00",
            "Hindi",
            "Parachute, Saffola",
            28,
            2798,
            "No clear opportunity",
            "No",
        ),
    ],
    "Call_Scenarios": [("CS01", "Interested retailer", "Setup", "Behaviour", "Pass")],
}


@pytest.fixture
def make_workbook(tmp_path):
    """Write a small workbook; `rows`/`headers` override per-sheet contents."""

    def _make(rows: dict | None = None, headers: dict | None = None) -> Path:
        rows = {**MINIMAL_ROWS, **(rows or {})}
        headers = headers or {}
        wb = Workbook()
        wb.remove(wb.active)
        for spec in SPECS:
            ws = wb.create_sheet(spec.name)
            ws.append(headers.get(spec.name, [c.header for c in spec.columns]))
            for row in rows[spec.name]:
                ws.append(list(row))
        path = tmp_path / "workbook.xlsx"
        wb.save(path)
        return path

    return _make
