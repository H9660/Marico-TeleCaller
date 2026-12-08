from datetime import date
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class Availability(StrEnum):
    AVAILABLE = "AVAILABLE"  # stock covers the request (or is non-zero if none asked)
    INSUFFICIENT_STOCK = "INSUFFICIENT_STOCK"  # some stock, less than requested
    OUT_OF_STOCK = "OUT_OF_STOCK"  # zero units
    NOT_STOCKED = "NOT_STOCKED"  # the distributor has no row for this SKU


class StockCheck(BaseModel):
    """Result of checking one SKU at one distributor (FR-10, ADR-008)."""

    model_config = ConfigDict(frozen=True)

    distributor_id: str
    sku_id: str
    availability: Availability
    available_units: int  # never accept more than this
    requested_units: int | None = None
    stock_status: str | None = None  # workbook label, e.g. "Low stock"; informational
    snapshot_at: date | None = None  # D-15: shown, not used to reject as stale

    @property
    def orderable(self) -> bool:
        return self.availability == Availability.AVAILABLE
