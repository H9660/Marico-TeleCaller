"""Distributor inventory, owned by the inventory module. Source: `Distributor_Inventory`."""

from datetime import date

from sqlalchemy import CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class DistributorInventory(Base):
    __tablename__ = "distributor_inventory"
    __table_args__ = (
        CheckConstraint("available_stock_units >= 0", name="available_non_negative"),
        CheckConstraint("snapshot_stock_units >= 0", name="snapshot_non_negative"),
    )

    distributor_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    sku_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    # Current orderable stock. Starts equal to the snapshot; submitted prototype orders
    # decrement it (plan D-12). An order may never exceed it.
    available_stock_units: Mapped[int]
    # The workbook value as loaded, kept for audit.
    snapshot_stock_units: Mapped[int]
    stock_status: Mapped[str] = mapped_column(String(32))  # Available | Low stock | Out of stock
    last_updated: Mapped[date]
