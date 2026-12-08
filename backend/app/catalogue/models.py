"""Catalogue tables, owned by the catalogue module. Source: workbook `Product_Master`."""

from decimal import Decimal

from sqlalchemy import CheckConstraint, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        CheckConstraint("moq_units >= 1", name="moq_positive"),
        CheckConstraint("distributor_billing_price_inr >= 0", name="billing_price_non_negative"),
        CheckConstraint("mrp_inr >= 0", name="mrp_non_negative"),
    )

    sku_id: Mapped[str] = mapped_column(String(16), primary_key=True)  # e.g. P001
    brand: Mapped[str] = mapped_column(String(64))
    product_name: Mapped[str] = mapped_column(String(128))
    pack_size: Mapped[str] = mapped_column(String(32))  # verbatim, e.g. "500 ml", "1 litre"
    category: Mapped[str] = mapped_column(String(64))
    mrp_inr: Mapped[Decimal] = mapped_column(Numeric(10, 2))  # reference only
    # The only price used for order-value calculations (challenge data rule).
    distributor_billing_price_inr: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    # Base unit an order quantity counts, e.g. "piece", "1-litre pack". The workbook has
    # no box/carton conversions (ADR-007): those are always clarified with the retailer.
    selling_unit: Mapped[str] = mapped_column(String(32))
    moq_units: Mapped[int]
