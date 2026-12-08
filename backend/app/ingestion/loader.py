"""Load parsed workbook data into PostgreSQL.

A full refresh inside the caller's transaction: existing reference rows are replaced, so
loading the same workbook twice gives identical tables (idempotent). Note that this also
resets `available_stock_units` to the snapshot, undoing any prototype order decrements.

Ingestion is the one place that writes several modules' tables; it is a bulk-load path,
not a runtime dependency between modules.
"""

from dataclasses import dataclass

from sqlalchemy import delete, insert
from sqlalchemy.orm import Session

from app.catalogue.models import Product
from app.ingestion.workbook import WorkbookData
from app.inventory.models import DistributorInventory
from app.retailers.models import PurchaseHistory, Retailer, RetailerPreference
from app.scenarios.catalogue import ProjectScenario, catalogue_rows
from app.scenarios.models import CallScenario


@dataclass(frozen=True)
class LoadSummary:
    retailers: int
    products: int
    purchase_history: int
    inventory: int
    preferences: int
    call_scenarios: int


def load_reference_data(
    session: Session, data: WorkbookData, project_scenarios: tuple[ProjectScenario, ...] = ()
) -> LoadSummary:
    """Replace all reference data and the scenario catalogue. The caller commits."""
    # Children before parents.
    for model in (
        PurchaseHistory,
        RetailerPreference,
        Retailer,
        Product,
        DistributorInventory,
        CallScenario,
    ):
        session.execute(delete(model))

    inventory_rows = [
        {**row, "snapshot_stock_units": row["available_stock_units"]} for row in data.inventory
    ]
    scenario_rows = catalogue_rows(data.call_scenarios, project_scenarios)
    for model, rows in (
        (Product, data.products),
        (Retailer, data.retailers),
        (RetailerPreference, data.preferences),
        (PurchaseHistory, data.purchase_history),
        (DistributorInventory, inventory_rows),
        (CallScenario, scenario_rows),
    ):
        if rows:
            session.execute(insert(model), rows)
    session.flush()

    return LoadSummary(
        retailers=len(data.retailers),
        products=len(data.products),
        purchase_history=len(data.purchase_history),
        inventory=len(data.inventory),
        preferences=len(data.preferences),
        call_scenarios=len(scenario_rows),
    )
