"""Parse and validate the synthetic-data workbook.

The workbook is ground truth (owner decision 2026-12-08). Values are kept verbatim except
where a type is needed (numbers, dates, Yes/No, calling windows, brand lists). Every
problem is collected and reported together; nothing is loaded from an invalid workbook.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


@dataclass(frozen=True)
class Problem:
    sheet: str
    row: int | None  # 1-based Excel row number; None for sheet-level problems
    column: str | None
    message: str

    def __str__(self) -> str:
        where = self.sheet + (f" row {self.row}" if self.row else "")
        where += f" [{self.column}]" if self.column else ""
        return f"{where}: {self.message}"


class WorkbookValidationError(Exception):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        lines = "\n".join(f"  - {p}" for p in problems[:50])
        more = f"\n  ... and {len(problems) - 50} more" if len(problems) > 50 else ""
        super().__init__(f"workbook is invalid ({len(problems)} problems):\n{lines}{more}")


class _CellError(ValueError):
    pass


# --- cell parsers ----------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise _CellError("is blank")
    return str(value).strip()


def _int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        raise _CellError(f"expected a whole number, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str) and re.fullmatch(r"\s*-?\d+\s*", value):
        return int(value)
    raise _CellError(f"expected a whole number, got {value!r}")


def _non_negative_int(value: Any) -> int:
    number = _int(value)
    if number < 0:
        raise _CellError(f"must not be negative, got {number}")
    return number


def _money(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, AttributeError):
        raise _CellError(f"expected an amount, got {value!r}") from None
    if amount < 0 or not amount.is_finite():
        raise _CellError(f"expected a non-negative amount, got {value!r}")
    return amount


def _date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            pass
    raise _CellError(f"expected a date (YYYY-MM-DD), got {value!r}")


def _yes_no(value: Any) -> bool:
    text = _text(value).lower()
    if text in ("yes", "no"):
        return text == "yes"
    raise _CellError(f"expected Yes or No, got {value!r}")


def _brand_list(value: Any) -> list[str]:
    brands = [b.strip() for b in _text(value).split(",") if b.strip()]
    if not brands:
        raise _CellError("has no brands")
    return brands


_WINDOW = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def parse_calling_window(value: Any) -> tuple[time, time]:
    match = _WINDOW.match(_text(value))
    if not match:
        raise _CellError(f"expected HH:MM-HH:MM, got {value!r}")
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    try:
        start, end = time(h1, m1), time(h2, m2)
    except ValueError:
        raise _CellError(f"invalid time in {value!r}") from None
    if start >= end:
        raise _CellError(f"window must end after it starts, got {value!r}")
    return start, end


# --- sheet specifications ----------------------------------------------------------------

Parser = Callable[[Any], Any]


@dataclass(frozen=True)
class Column:
    header: str  # exact workbook header
    target: str  # output key (ORM column name)
    parse: Parser


@dataclass(frozen=True)
class SheetSpec:
    name: str
    columns: tuple[Column, ...]
    key: tuple[str, ...]  # output keys that must be unique per row


SPECS: tuple[SheetSpec, ...] = (
    SheetSpec(
        "Retailer_Master",
        (
            Column("Retailer_ID", "retailer_id", _text),
            Column("Retailer_Name", "retailer_name", _text),
            Column("City", "city", _text),
            Column("State", "state", _text),
            Column("Preferred_Language", "preferred_language", _text),
            Column("Outlet_Type", "outlet_type", _text),
            Column("Retailer_Segment", "retailer_segment", _text),
            Column("Distributor_ID", "distributor_id", _text),
            Column("Synthetic_Contact_ID", "synthetic_contact_id", _text),
            Column("Estimated_Monthly_Sales_INR", "estimated_monthly_sales_inr", _non_negative_int),
        ),
        key=("retailer_id",),
    ),
    SheetSpec(
        "Product_Master",
        (
            Column("SKU_ID", "sku_id", _text),
            Column("Brand", "brand", _text),
            Column("Product_Name", "product_name", _text),
            Column("Pack_Size", "pack_size", _text),
            Column("Category", "category", _text),
            Column("MRP_INR", "mrp_inr", _money),
            Column("Distributor_Billing_Price_INR", "distributor_billing_price_inr", _money),
            Column("Selling_Unit", "selling_unit", _text),
            Column("MOQ_Units", "moq_units", _non_negative_int),
        ),
        key=("sku_id",),
    ),
    SheetSpec(
        "Purchase_History",
        (
            Column("Transaction_ID", "transaction_id", _text),
            Column("Retailer_ID", "retailer_id", _text),
            Column("SKU_ID", "sku_id", _text),
            Column("Order_Date", "order_date", _date),
            Column("Last_Order_Quantity_Units", "last_order_quantity_units", _non_negative_int),
            Column(
                "Previous_Order_Quantity_Units", "previous_order_quantity_units", _non_negative_int
            ),
            Column(
                "Average_Monthly_Quantity_Units",
                "average_monthly_quantity_units",
                _non_negative_int,
            ),
            Column("Days_Since_Last_Order", "days_since_last_order_at_snapshot", _non_negative_int),
        ),
        key=("transaction_id",),
    ),
    SheetSpec(
        "Distributor_Inventory",
        (
            Column("Distributor_ID", "distributor_id", _text),
            Column("SKU_ID", "sku_id", _text),
            Column("Available_Stock_Units", "available_stock_units", _non_negative_int),
            Column("Stock_Status", "stock_status", _text),
            Column("Last_Updated", "last_updated", _date),
        ),
        key=("distributor_id", "sku_id"),
    ),
    SheetSpec(
        "Retailer_Preferences",
        (
            Column("Retailer_ID", "retailer_id", _text),
            Column("Preferred_Calling_Window", "calling_window", parse_calling_window),
            Column("Preferred_Language", "preferred_language", _text),
            Column("Preferred_Brands", "preferred_brands", _brand_list),
            Column("Purchase_Frequency_Days", "purchase_frequency_days", _non_negative_int),
            Column("Typical_Order_Value_INR", "typical_order_value_inr", _non_negative_int),
            Column("Cross_Sell_Opportunity", "cross_sell_opportunity", _text),
            Column("Do_Not_Call_Flag", "do_not_call", _yes_no),
        ),
        key=("retailer_id",),
    ),
    SheetSpec(
        "Call_Scenarios",
        (
            Column("Scenario_ID", "scenario_id", _text),
            Column("Scenario_Name", "name", _text),
            Column("Retailer_Statement_or_Setup", "setup", _text),
            Column("Expected_Agent_Behaviour", "expected_behaviour", _text),
            Column("Pass_Criteria", "pass_criteria", _text),
        ),
        key=("scenario_id",),
    ),
)


@dataclass
class WorkbookData:
    retailers: list[dict[str, Any]] = field(default_factory=list)
    products: list[dict[str, Any]] = field(default_factory=list)
    purchase_history: list[dict[str, Any]] = field(default_factory=list)
    inventory: list[dict[str, Any]] = field(default_factory=list)
    preferences: list[dict[str, Any]] = field(default_factory=list)
    call_scenarios: list[dict[str, Any]] = field(default_factory=list)
    readme: dict[str, str] = field(default_factory=dict)


_SHEET_TO_ATTR = {
    "Retailer_Master": "retailers",
    "Product_Master": "products",
    "Purchase_History": "purchase_history",
    "Distributor_Inventory": "inventory",
    "Retailer_Preferences": "preferences",
    "Call_Scenarios": "call_scenarios",
}


def _parse_sheet(spec: SheetSpec, rows: list[tuple], problems: list[Problem]) -> list[dict]:
    if not rows:
        problems.append(Problem(spec.name, None, None, "sheet is empty"))
        return []
    header = tuple("" if v is None else str(v).strip() for v in rows[0])
    expected = tuple(c.header for c in spec.columns)
    if header[: len(expected)] != expected or any(header[len(expected) :]):
        problems.append(
            Problem(spec.name, 1, None, f"header {list(header)} != expected {list(expected)}")
        )
        return []

    parsed: list[dict] = []
    seen_keys: dict[tuple, int] = {}
    for excel_row, raw in enumerate(rows[1:], start=2):
        if all(v is None or (isinstance(v, str) and not v.strip()) for v in raw):
            continue  # trailing blank rows
        record: dict[str, Any] = {}
        ok = True
        for index, column in enumerate(spec.columns):
            value = raw[index] if index < len(raw) else None
            try:
                record[column.target] = column.parse(value)
            except _CellError as exc:
                problems.append(Problem(spec.name, excel_row, column.header, str(exc)))
                ok = False
        if not ok:
            continue
        key = tuple(record[k] for k in spec.key)
        if key in seen_keys:
            problems.append(
                Problem(
                    spec.name,
                    excel_row,
                    None,
                    f"duplicate key {key} (first at row {seen_keys[key]})",
                )
            )
            continue
        seen_keys[key] = excel_row
        parsed.append(record)
    return parsed


def _parse_readme(rows: list[tuple]) -> dict[str, str]:
    readme: dict[str, str] = {}
    for row in rows:
        if len(row) >= 2 and row[0] is not None and row[1] is not None:
            readme[str(row[0]).strip()] = str(row[1]).strip()
    return readme


def read_workbook(path: Path | str) -> WorkbookData:
    """Parse every data sheet. Raises WorkbookValidationError listing all problems."""
    workbook = load_workbook(Path(path), read_only=True, data_only=True)
    try:
        problems: list[Problem] = []
        data = WorkbookData()
        for spec in SPECS:
            if spec.name not in workbook.sheetnames:
                problems.append(Problem(spec.name, None, None, "sheet is missing"))
                continue
            rows = list(workbook[spec.name].iter_rows(values_only=True))
            setattr(data, _SHEET_TO_ATTR[spec.name], _parse_sheet(spec, rows, problems))
        if "README" in workbook.sheetnames:
            data.readme = _parse_readme(list(workbook["README"].iter_rows(values_only=True)))
    finally:
        workbook.close()

    if problems:
        raise WorkbookValidationError(problems)

    for pref in data.preferences:  # split the parsed window into the two stored columns
        pref["calling_window_start"], pref["calling_window_end"] = pref.pop("calling_window")
    return data
