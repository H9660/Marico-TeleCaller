from app.ingestion.quality import Severity, has_errors
from app.ingestion.service import check_workbook


def _codes(findings, severity=None):
    return [f.code for f in findings if severity is None or f.severity == severity]


def test_real_workbook_has_no_errors(workbook_data):
    findings = check_workbook(workbook_data)
    assert not has_errors(findings), [str(f) for f in findings]


def test_real_workbook_flags_known_readme_discrepancies(workbook_data):
    findings = check_workbook(workbook_data)
    mismatches = [f.message for f in findings if f.code == "README_COUNT_MISMATCH"]
    assert len(mismatches) == 2
    assert any("100 distributor-SKU inventory rows, sheet has 200" in m for m in mismatches)
    assert any("20 test scenarios, sheet has 19" in m for m in mismatches)


def test_real_workbook_reports_facts_that_shape_behaviour(workbook_data):
    findings = {f.code: f.message for f in check_workbook(workbook_data)}
    assert "no box/carton/case conversions" in findings["SELLING_UNITS"]
    assert "2026-11-20 for 1000/1000 rows" in findings["HISTORY_SNAPSHOT_DATE"]
    assert "['R001', 'R025', 'R082']" in findings["DO_NOT_CALL"]


def test_unknown_sku_in_history_is_an_error(workbook_data):
    workbook_data.purchase_history[0]["sku_id"] = "P999"
    findings = check_workbook(workbook_data)
    assert "HISTORY_UNKNOWN_SKU" in _codes(findings, Severity.ERROR)


def test_retailer_without_preferences_is_an_error(workbook_data):
    workbook_data.preferences = [p for p in workbook_data.preferences if p["retailer_id"] != "R010"]
    findings = check_workbook(workbook_data)
    assert "RETAILER_WITHOUT_PREFERENCES" in _codes(findings, Severity.ERROR)


def test_unmapped_cross_sell_value_is_an_error(workbook_data):
    workbook_data.preferences[0]["cross_sell_opportunity"] = "Brand new opportunity"
    assert "CROSS_SELL_UNMAPPED" in _codes(check_workbook(workbook_data), Severity.ERROR)


def test_unknown_language_is_an_error(workbook_data):
    workbook_data.retailers[0]["preferred_language"] = "Klingon"
    assert "UNKNOWN_LANGUAGE" in _codes(check_workbook(workbook_data), Severity.ERROR)


def test_stock_status_disagreeing_with_quantity_is_a_warning(workbook_data):
    row = next(r for r in workbook_data.inventory if r["available_stock_units"] == 0)
    row["stock_status"] = "Available"
    assert "STOCK_STATUS_MISMATCH" in _codes(check_workbook(workbook_data), Severity.WARNING)


def test_missing_distributor_sku_row_is_a_warning(workbook_data):
    workbook_data.inventory = [
        r for r in workbook_data.inventory if (r["distributor_id"], r["sku_id"]) != ("D003", "P004")
    ]
    findings = check_workbook(workbook_data)
    assert "DISTRIBUTOR_SKU_NOT_STOCKED" in _codes(findings, Severity.WARNING)
    assert not has_errors(findings)


def test_language_mismatch_between_sheets_is_a_warning(workbook_data):
    workbook_data.preferences[0]["preferred_language"] = "Tamil"
    assert "LANGUAGE_MISMATCH" in _codes(check_workbook(workbook_data), Severity.WARNING)
