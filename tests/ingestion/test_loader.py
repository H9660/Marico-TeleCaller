from datetime import time

import pytest
from sqlalchemy import func, select, text

from app.catalogue.models import Product
from app.ingestion.service import DataQualityError, ingest_workbook
from app.ingestion.workbook import WorkbookValidationError
from app.inventory.models import DistributorInventory
from app.retailers.models import PurchaseHistory, Retailer, RetailerPreference
from app.scenarios.catalogue import load_project_scenarios
from app.scenarios.models import CallScenario

from .conftest import MINIMAL_ROWS, WORKBOOK_PATH

pytestmark = pytest.mark.db

TABLES = (
    "retailers",
    "products",
    "purchase_history",
    "distributor_inventory",
    "retailer_preferences",
    "call_scenarios",
)


def _counts(session) -> dict[str, int]:
    return {t: session.execute(text(f"SELECT count(*) FROM {t}")).scalar_one() for t in TABLES}


def _fingerprint(session) -> dict[str, str]:
    """An order-independent hash of every table's full contents."""
    return {
        t: session.execute(
            text(f"SELECT md5(string_agg(x::text, '|' ORDER BY x::text)) FROM {t} x")
        ).scalar_one()
        for t in TABLES
    }


def test_load_produces_ground_truth_counts(db_session):
    result = ingest_workbook(db_session, WORKBOOK_PATH)
    assert _counts(db_session) == {
        "retailers": 100,
        "products": 20,
        "purchase_history": 1000,
        "distributor_inventory": 200,
        "retailer_preferences": 100,
        "call_scenarios": 19 + len(load_project_scenarios()),
    }
    assert result.summary.inventory == 200


def test_scenario_catalogue_is_source_tagged(db_session):
    ingest_workbook(db_session, WORKBOOK_PATH)
    by_source = dict(
        db_session.execute(
            select(CallScenario.source, func.count()).group_by(CallScenario.source)
        ).all()
    )
    assert by_source == {"WORKBOOK": 19, "PROJECT": len(load_project_scenarios())}

    ex02 = db_session.get(CallScenario, "EX02")
    assert (ex02.source, ex02.name) == ("PROJECT", "Angry during cross-sell")
    assert db_session.get(CallScenario, "CS07").name == "Box versus piece"


def test_loading_twice_is_idempotent(db_session):
    ingest_workbook(db_session, WORKBOOK_PATH)
    first = _fingerprint(db_session)
    ingest_workbook(db_session, WORKBOOK_PATH)
    assert _fingerprint(db_session) == first


def test_loaded_values_match_workbook(db_session):
    ingest_workbook(db_session, WORKBOOK_PATH)

    r001 = db_session.get(Retailer, "R001")
    assert (r001.retailer_name, r001.distributor_id, r001.preferred_language) == (
        "Sharma Traders",
        "D001",
        "Hindi",
    )
    pref = db_session.get(RetailerPreference, "R001")
    assert pref.do_not_call is True
    assert pref.preferred_brands == ["Set Wet", "Nihar", "Saffola"]
    assert (pref.calling_window_start, pref.calling_window_end) == (time(15), time(17))

    stock = db_session.get(DistributorInventory, ("D005", "P006"))
    assert (stock.available_stock_units, stock.stock_status) == (0, "Out of stock")
    mismatched = db_session.scalar(
        select(func.count())
        .select_from(DistributorInventory)
        .where(
            DistributorInventory.snapshot_stock_units != DistributorInventory.available_stock_units
        )
    )
    assert mismatched == 0


def test_cross_module_integrity_holds_after_load(db_session):
    ingest_workbook(db_session, WORKBOOK_PATH)
    product_ids = set(db_session.scalars(select(Product.sku_id)))

    history_skus = set(db_session.scalars(select(PurchaseHistory.sku_id).distinct()))
    assert history_skus <= product_ids

    # Every retailer's mapped distributor stocks every catalogue SKU (a row per SKU).
    rows_per_distributor = dict(
        db_session.execute(
            select(DistributorInventory.distributor_id, func.count()).group_by(
                DistributorInventory.distributor_id
            )
        ).all()
    )
    for distributor in set(db_session.scalars(select(Retailer.distributor_id))):
        assert rows_per_distributor[distributor] == len(product_ids)


def test_data_quality_error_loads_nothing(db_session, make_workbook):
    ingest_workbook(db_session, WORKBOOK_PATH)
    before = _fingerprint(db_session)

    bad_pref = list(MINIMAL_ROWS["Retailer_Preferences"][0])
    bad_pref[6] = "Unmapped opportunity"
    with pytest.raises(DataQualityError, match="CROSS_SELL_UNMAPPED"):
        ingest_workbook(db_session, make_workbook(rows={"Retailer_Preferences": [bad_pref]}))

    assert _fingerprint(db_session) == before


def test_invalid_workbook_loads_nothing(db_session, make_workbook):
    ingest_workbook(db_session, WORKBOOK_PATH)
    before = _fingerprint(db_session)

    with pytest.raises(WorkbookValidationError):
        ingest_workbook(db_session, make_workbook(headers={"Product_Master": ["wrong"]}))

    assert _fingerprint(db_session) == before
