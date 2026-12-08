"""Catalogue service: the only way other modules read product data (FR-06)."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalogue.matching import match_products
from app.catalogue.models import Product
from app.catalogue.packs import parse_pack_size
from app.catalogue.schemas import ProductInfo, ProductSearchResult
from app.core.errors import AppError


def _to_info(row: Product) -> ProductInfo:
    pack = parse_pack_size(row.pack_size)
    return ProductInfo(
        sku_id=row.sku_id,
        brand=row.brand,
        product_name=row.product_name,
        pack_size=row.pack_size,
        category=row.category,
        mrp_inr=row.mrp_inr,
        distributor_billing_price_inr=row.distributor_billing_price_inr,
        selling_unit=row.selling_unit,
        moq_units=row.moq_units,
        pack_base_quantity=pack.base_quantity,
        pack_dimension=pack.dimension,
    )


def list_products(session: Session) -> list[ProductInfo]:
    return [_to_info(p) for p in session.scalars(select(Product).order_by(Product.sku_id))]


def get_products(session: Session, sku_ids: set[str]) -> dict[str, ProductInfo]:
    """Products by ID in one query; unknown IDs are simply absent."""
    if not sku_ids:
        return {}
    rows = session.scalars(select(Product).where(Product.sku_id.in_(sku_ids)))
    return {p.sku_id: _to_info(p) for p in rows}


def get_product(session: Session, sku_id: str) -> ProductInfo:
    row = session.get(Product, sku_id)
    if row is None:
        raise AppError(
            "UNKNOWN_SKU",
            "That product is not in the catalogue.",
            http_status=404,
            details={"sku_id": sku_id},
        )
    return _to_info(row)


def find_products(session: Session, text: str) -> ProductSearchResult:
    """Resolve a spoken product reference to catalogue candidates (tool `find_products`)."""
    return match_products(list_products(session), text)
