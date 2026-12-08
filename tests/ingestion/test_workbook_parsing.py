from datetime import date, time
from decimal import Decimal

import pytest

from app.ingestion.workbook import (
    WorkbookValidationError,
    _CellError,
    parse_calling_window,
    read_workbook,
)


def test_real_workbook_parses_with_ground_truth_counts(workbook_data):
    assert len(workbook_data.retailers) == 100
    assert len(workbook_data.products) == 20
    assert len(workbook_data.purchase_history) == 1000
    assert len(workbook_data.inventory) == 200
    assert len(workbook_data.preferences) == 100
    assert [s["scenario_id"] for s in workbook_data.call_scenarios] == [
        f"CS{n:02d}" for n in range(1, 20)
    ]


def test_real_workbook_values_are_typed_and_verbatim(workbook_data):
    p001 = next(p for p in workbook_data.products if p["sku_id"] == "P001")
    assert p001["pack_size"] == "500 ml"
    assert p001["distributor_billing_price_inr"] == Decimal("176")
    assert p001["selling_unit"] == "piece"

    r001_pref = next(p for p in workbook_data.preferences if p["retailer_id"] == "R001")
    assert r001_pref["do_not_call"] is True
    assert r001_pref["preferred_brands"] == ["Set Wet", "Nihar", "Saffola"]
    assert (r001_pref["calling_window_start"], r001_pref["calling_window_end"]) == (
        time(15, 0),
        time(17, 0),
    )

    t1 = next(h for h in workbook_data.purchase_history if h["transaction_id"] == "T00001")
    assert t1["order_date"] == date(2026, 11, 11)
    assert t1["days_since_last_order_at_snapshot"] == 9


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("15:00-17:00", (time(15), time(17))), (" 9:30 - 12:00 ", (time(9, 30), time(12)))],
)
def test_calling_window_parses(raw, expected):
    assert parse_calling_window(raw) == expected


@pytest.mark.parametrize("raw", ["17:00-15:00", "25:00-26:00", "evening", "", None])
def test_calling_window_rejects_bad_values(raw):
    with pytest.raises(_CellError):
        parse_calling_window(raw)


def test_minimal_workbook_is_valid(make_workbook):
    data = read_workbook(make_workbook())
    assert len(data.retailers) == 1
    assert data.preferences[0]["preferred_brands"] == ["Parachute", "Saffola"]


def test_all_cell_problems_are_reported_together_with_row_numbers(make_workbook):
    path = make_workbook(
        rows={
            "Product_Master": [
                ("P001", "Parachute", "Coconut Oil", "500 ml", "Oil", 220, -5, "piece", 1),
                ("P002", "Parachute", "Coconut Oil", "", "Oil", 105, 84, "piece", "one"),
            ],
            "Retailer_Preferences": [
                (
                    "R001",
                    "15:00-17:00",
                    "Hindi",
                    "Parachute",
                    28,
                    2798,
                    "No clear opportunity",
                    "Maybe",
                ),
            ],
        }
    )
    with pytest.raises(WorkbookValidationError) as exc:
        read_workbook(path)

    problems = {(p.sheet, p.row, p.column) for p in exc.value.problems}
    assert problems == {
        ("Product_Master", 2, "Distributor_Billing_Price_INR"),
        ("Product_Master", 3, "Pack_Size"),
        ("Product_Master", 3, "MOQ_Units"),
        ("Retailer_Preferences", 2, "Do_Not_Call_Flag"),
    }


def test_duplicate_keys_are_rejected(make_workbook):
    inventory = [("D001", "P001", 10, "Available", "2026-11-20")] * 2
    with pytest.raises(WorkbookValidationError) as exc:
        read_workbook(make_workbook(rows={"Distributor_Inventory": inventory}))
    assert "duplicate key ('D001', 'P001')" in str(exc.value)


def test_header_mismatch_is_rejected(make_workbook):
    headers = {"Product_Master": ["SKU", "Brand"]}
    with pytest.raises(WorkbookValidationError) as exc:
        read_workbook(make_workbook(headers=headers))
    assert any(p.sheet == "Product_Master" and p.row == 1 for p in exc.value.problems)
