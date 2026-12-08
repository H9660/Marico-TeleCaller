"""Data-quality report for the parsed workbook (plan M2).

Severity:
- error:   breaks a business rule the app relies on; the loader refuses to load.
- warning: a discrepancy worth knowing (e.g. the README disagrees with the data).
- info:    a fact about the data that shapes behaviour (e.g. no box/carton conversions).

The sheets are ground truth; README claims are compared against them, never the reverse.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum

from app.ingestion.workbook import WorkbookData


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


@dataclass(frozen=True)
class Finding:
    severity: Severity
    code: str
    message: str

    def __str__(self) -> str:
        return f"[{self.severity.value.upper()}] {self.code}: {self.message}"


# README "Records" phrase -> WorkbookData attribute it describes.
_README_COUNT_PHRASES = {
    "retailers": "retailers",
    "skus": "products",
    "purchase-history rows": "purchase_history",
    "distributor-sku inventory rows": "inventory",
    "preference rows": "preferences",
    "test scenarios": "call_scenarios",
}
_OUT_OF_STOCK = "out of stock"


def _readme_count_findings(data: WorkbookData) -> list[Finding]:
    records = data.readme.get("Records")
    if not records:
        return [Finding(Severity.INFO, "README_COUNTS_ABSENT", "README has no 'Records' row")]
    findings = []
    for number, raw_phrase in re.findall(r"([\d,]+)\s+([^;]+)", records):
        phrase = raw_phrase.strip().rstrip(".")
        attr = _README_COUNT_PHRASES.get(phrase.lower())
        if attr is None:
            continue
        claimed, actual = int(number.replace(",", "")), len(getattr(data, attr))
        if claimed != actual:
            findings.append(
                Finding(
                    Severity.WARNING,
                    "README_COUNT_MISMATCH",
                    f"README claims {claimed} {phrase}, sheet has {actual} (sheet is ground truth)",
                )
            )
    return findings


def build_report(
    data: WorkbookData,
    *,
    cross_sell_values: set[str],
    language_names: set[str],
    project_scenario_ids: set[str] = frozenset(),
) -> list[Finding]:
    findings: list[Finding] = _readme_count_findings(data)
    error, warn, info = Severity.ERROR, Severity.WARNING, Severity.INFO

    retailer_ids = {r["retailer_id"] for r in data.retailers}
    sku_ids = {p["sku_id"] for p in data.products}
    pref_ids = {p["retailer_id"] for p in data.preferences}

    # Referential integrity across sheets (no cross-module FKs in the database).
    unknown = sorted({h["sku_id"] for h in data.purchase_history} - sku_ids)
    if unknown:
        findings.append(Finding(error, "HISTORY_UNKNOWN_SKU", f"unknown SKUs: {unknown}"))
    unknown = sorted({h["retailer_id"] for h in data.purchase_history} - retailer_ids)
    if unknown:
        findings.append(Finding(error, "HISTORY_UNKNOWN_RETAILER", f"unknown: {unknown}"))
    unknown = sorted({i["sku_id"] for i in data.inventory} - sku_ids)
    if unknown:
        findings.append(Finding(error, "INVENTORY_UNKNOWN_SKU", f"unknown SKUs: {unknown}"))
    if pref_ids - retailer_ids:
        findings.append(
            Finding(error, "PREFERENCES_UNKNOWN_RETAILER", f"{sorted(pref_ids - retailer_ids)}")
        )
    if retailer_ids - pref_ids:
        findings.append(
            Finding(
                error,
                "RETAILER_WITHOUT_PREFERENCES",
                f"no preferences (DND/window unknown): {sorted(retailer_ids - pref_ids)}",
            )
        )

    # Every mapped distributor should have stock rows; a missing row means "not orderable".
    stocked: dict[str, set[str]] = defaultdict(set)
    for row in data.inventory:
        stocked[row["distributor_id"]].add(row["sku_id"])
    for distributor in sorted({r["distributor_id"] for r in data.retailers}):
        if distributor not in stocked:
            findings.append(
                Finding(error, "DISTRIBUTOR_WITHOUT_INVENTORY", f"{distributor} has no rows")
            )
        elif missing := sorted(sku_ids - stocked[distributor]):
            findings.append(
                Finding(
                    warn,
                    "DISTRIBUTOR_SKU_NOT_STOCKED",
                    f"{distributor} has no row for {missing} (treated as unavailable)",
                )
            )

    # Stock status must agree with the quantity, or the agent would mis-state availability.
    for row in data.inventory:
        is_zero = row["available_stock_units"] == 0
        says_out = row["stock_status"].strip().lower() == _OUT_OF_STOCK
        if is_zero != says_out:
            findings.append(
                Finding(
                    warn,
                    "STOCK_STATUS_MISMATCH",
                    f"{row['distributor_id']}/{row['sku_id']}: {row['available_stock_units']} "
                    f"units but status {row['stock_status']!r}",
                )
            )

    # Language: values must be known, and master/preferences must agree.
    master_lang = {r["retailer_id"]: r["preferred_language"] for r in data.retailers}
    unknown_langs = sorted(
        (
            {r["preferred_language"] for r in data.retailers}
            | {p["preferred_language"] for p in data.preferences}
        )
        - language_names
    )
    if unknown_langs:
        findings.append(Finding(error, "UNKNOWN_LANGUAGE", f"no language code for {unknown_langs}"))
    mismatched = sorted(
        p["retailer_id"]
        for p in data.preferences
        if p["retailer_id"] in master_lang
        and p["preferred_language"] != master_lang[p["retailer_id"]]
    )
    if mismatched:
        findings.append(
            Finding(warn, "LANGUAGE_MISMATCH", f"master vs preferences differ for {mismatched}")
        )

    # Cross-sell values must all be mapped to concrete SKUs.
    unmapped = sorted({p["cross_sell_opportunity"] for p in data.preferences} - cross_sell_values)
    if unmapped:
        findings.append(Finding(error, "CROSS_SELL_UNMAPPED", f"no SKU mapping for {unmapped}"))

    # Project scenarios supplement the sheet and must never shadow a workbook scenario.
    clashes = sorted(project_scenario_ids & {s["scenario_id"] for s in data.call_scenarios})
    if clashes:
        findings.append(
            Finding(error, "SCENARIO_ID_CLASH", f"project scenarios reuse workbook IDs {clashes}")
        )

    # Facts that shape behaviour.
    units = Counter(p["selling_unit"] for p in data.products)
    findings.append(
        Finding(
            info,
            "SELLING_UNITS",
            f"base selling units {dict(units)}; no box/carton/case conversions are supplied, so "
            "those are clarified with the retailer (ADR-007)",
        )
    )
    implied = Counter(
        h["order_date"] + timedelta(days=h["days_since_last_order_at_snapshot"])
        for h in data.purchase_history
    )
    if implied:
        as_of, count = implied.most_common(1)[0]
        findings.append(
            Finding(
                info,
                "HISTORY_SNAPSHOT_DATE",
                f"Days_Since_Last_Order is relative to {as_of} for {count}/"
                f"{len(data.purchase_history)} rows; runtime uses today - Order_Date (D-4)",
            )
        )
    dnc = sorted(p["retailer_id"] for p in data.preferences if p["do_not_call"])
    findings.append(Finding(info, "DO_NOT_CALL", f"{len(dnc)} retailers are DND: {dnc}"))
    return findings


def has_errors(findings: list[Finding]) -> bool:
    return any(f.severity == Severity.ERROR for f in findings)
