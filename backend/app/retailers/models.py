"""Retailer tables, owned by the retailers module.

Sources: workbook `Retailer_Master`, `Retailer_Preferences`, `Purchase_History`.
`distributor_id` and `sku_id` refer to other modules, so they carry no database foreign
key; their integrity is checked by the ingestion data-quality report.
"""

from datetime import date, time

from sqlalchemy import ARRAY, CheckConstraint, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class Retailer(Base):
    __tablename__ = "retailers"

    retailer_id: Mapped[str] = mapped_column(String(16), primary_key=True)  # e.g. R001
    retailer_name: Mapped[str] = mapped_column(String(128))
    city: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(64))
    preferred_language: Mapped[str] = mapped_column(String(32))  # verbatim, e.g. "Hindi"
    outlet_type: Mapped[str] = mapped_column(String(32))
    retailer_segment: Mapped[str] = mapped_column(String(32))
    # Retailer-to-distributor mapping: the only source for which stock applies (FR-10).
    distributor_id: Mapped[str] = mapped_column(String(16), index=True)
    synthetic_contact_id: Mapped[str] = mapped_column(String(32))  # not a phone number
    estimated_monthly_sales_inr: Mapped[int]


class RetailerPreference(Base):
    __tablename__ = "retailer_preferences"
    __table_args__ = (CheckConstraint("purchase_frequency_days > 0", name="frequency_positive"),)

    retailer_id: Mapped[str] = mapped_column(
        ForeignKey("retailers.retailer_id", ondelete="CASCADE"), primary_key=True
    )
    # Workbook "15:00-17:00", stored parsed; interpreted in the business time zone.
    calling_window_start: Mapped[time]
    calling_window_end: Mapped[time]
    preferred_language: Mapped[str] = mapped_column(String(32))
    preferred_brands: Mapped[list[str]] = mapped_column(ARRAY(Text))
    purchase_frequency_days: Mapped[int]
    typical_order_value_inr: Mapped[int]
    cross_sell_opportunity: Mapped[str] = mapped_column(String(128))  # categorical text
    do_not_call: Mapped[bool]


class PurchaseHistory(Base):
    """One summary row per retailer-SKU (the workbook is not a transaction log)."""

    __tablename__ = "purchase_history"
    __table_args__ = (
        UniqueConstraint("retailer_id", "sku_id", name="uq_purchase_history_retailer_sku"),
        CheckConstraint(
            "last_order_quantity_units >= 0 AND previous_order_quantity_units >= 0"
            " AND average_monthly_quantity_units >= 0",
            name="quantities_non_negative",
        ),
    )

    transaction_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(
        ForeignKey("retailers.retailer_id", ondelete="CASCADE"), index=True
    )
    sku_id: Mapped[str] = mapped_column(String(16))
    order_date: Mapped[date]  # date of the last order for this retailer-SKU
    last_order_quantity_units: Mapped[int]
    previous_order_quantity_units: Mapped[int]
    average_monthly_quantity_units: Mapped[int]
    # As supplied, relative to the workbook snapshot date (2026-11-20). Runtime logic uses
    # today − order_date instead (plan D-4); this is kept for audit and cross-checks.
    days_since_last_order_at_snapshot: Mapped[int]
