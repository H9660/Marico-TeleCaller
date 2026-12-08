from decimal import Decimal

import pytest

from app.catalogue.packs import Dimension
from app.catalogue.service import find_products, get_product, get_products, list_products
from app.core.errors import AppError

pytestmark = pytest.mark.db


def test_list_products_returns_whole_catalogue(db_session):
    products = list_products(db_session)
    assert [p.sku_id for p in products] == [f"P{n:03d}" for n in range(1, 21)]


def test_get_product_includes_prices_and_parsed_pack(db_session):
    p006 = get_product(db_session, "P006")
    assert (p006.product_name, p006.pack_size, p006.selling_unit) == (
        "Saffola Gold",
        "1 litre",
        "1-litre pack",
    )
    assert p006.distributor_billing_price_inr == Decimal("168")
    assert p006.mrp_inr == Decimal("210")
    assert (p006.pack_base_quantity, p006.pack_dimension) == (Decimal(1000), Dimension.VOLUME)


def test_unknown_sku_raises_stable_error(db_session):
    with pytest.raises(AppError) as exc:
        get_product(db_session, "P999")
    assert exc.value.code == "UNKNOWN_SKU"
    assert exc.value.http_status == 404


def test_get_products_skips_unknown_ids(db_session):
    assert set(get_products(db_session, {"P001", "P020", "P999"})) == {"P001", "P020"}
    assert get_products(db_session, set()) == {}


def test_find_products_uses_database_catalogue(db_session):
    result = find_products(db_session, "Parachute small bottle")
    assert result.ambiguous
    assert {c.sku_id for c in result.candidates} == {"P002", "P004", "P005"}
