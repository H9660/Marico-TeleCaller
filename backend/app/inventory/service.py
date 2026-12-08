"""Inventory service: stock checks against the retailer's mapped distributor only.

Availability is decided from `available_stock_units` (the data rule "never accept more
than available stock"), not from the workbook's text label, which is returned only for
information. No staleness rejection is applied to the snapshot (plan D-15).
"""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import AppError
from app.inventory.models import DistributorInventory
from app.inventory.schemas import Availability, StockCheck
from app.retailers.service import get_distributor_id


def _validate_quantity(requested_units: int | None) -> None:
    if requested_units is not None and (
        isinstance(requested_units, bool)
        or not isinstance(requested_units, int)
        or requested_units <= 0
    ):
        raise AppError(
            "INVALID_QUANTITY",
            "The quantity must be a whole number greater than zero.",
            details={"requested_units": requested_units},
        )


def _evaluate(
    distributor_id: str,
    sku_id: str,
    row: DistributorInventory | None,
    requested_units: int | None,
) -> StockCheck:
    if row is None:
        return StockCheck(
            distributor_id=distributor_id,
            sku_id=sku_id,
            availability=Availability.NOT_STOCKED,
            available_units=0,
            requested_units=requested_units,
        )
    available = row.available_stock_units
    if available == 0:
        availability = Availability.OUT_OF_STOCK
    elif requested_units is not None and requested_units > available:
        availability = Availability.INSUFFICIENT_STOCK
    else:
        availability = Availability.AVAILABLE
    return StockCheck(
        distributor_id=distributor_id,
        sku_id=sku_id,
        availability=availability,
        available_units=available,
        requested_units=requested_units,
        stock_status=row.stock_status,
        snapshot_at=row.last_updated,
    )


def check_stock(
    session: Session, distributor_id: str, sku_id: str, requested_units: int | None = None
) -> StockCheck:
    _validate_quantity(requested_units)
    row = session.get(DistributorInventory, (distributor_id, sku_id))
    return _evaluate(distributor_id, sku_id, row, requested_units)


def check_stock_for_retailer(
    session: Session, retailer_id: str, sku_id: str, requested_units: int | None = None
) -> StockCheck:
    """Tool `check_inventory`: always uses the retailer's mapped distributor."""
    return check_stock(session, get_distributor_id(session, retailer_id), sku_id, requested_units)


def get_distributor_stock(
    session: Session, distributor_id: str, sku_ids: set[str] | None = None
) -> dict[str, StockCheck]:
    """Availability of many SKUs at once (no per-SKU queries), e.g. for recommendations."""
    query = select(DistributorInventory).where(
        DistributorInventory.distributor_id == distributor_id
    )
    if sku_ids is not None:
        query = query.where(DistributorInventory.sku_id.in_(sku_ids))
    rows = {r.sku_id: r for r in session.scalars(query)}
    wanted = sku_ids if sku_ids is not None else set(rows)
    return {sku: _evaluate(distributor_id, sku, rows.get(sku), None) for sku in sorted(wanted)}


@dataclass(frozen=True)
class Shortfall:
    sku_id: str
    requested_units: int
    available_units: int


def _locked_rows(
    session: Session, distributor_id: str, sku_ids: list[str]
) -> dict[str, DistributorInventory]:
    # Locked in SKU order, so two orders can never wait on each other in a cycle.
    rows = session.scalars(
        select(DistributorInventory)
        .where(
            DistributorInventory.distributor_id == distributor_id,
            DistributorInventory.sku_id.in_(sku_ids),
        )
        .order_by(DistributorInventory.sku_id)
        .with_for_update()
    )
    return {r.sku_id: r for r in rows}


def allocate(session: Session, distributor_id: str, requests: dict[str, int]) -> list[Shortfall]:
    """Take units for an order, all or nothing (ADR-008, D-12).

    Returns the shortfalls and changes nothing if any line cannot be covered. The caller's
    transaction decides whether the change is kept.
    """
    for units in requests.values():
        _validate_quantity(units)
    if not requests:
        return []
    rows = _locked_rows(session, distributor_id, list(requests))
    shortfalls = []
    for sku_id, units in sorted(requests.items()):
        row = rows.get(sku_id)
        available = row.available_stock_units if row is not None else 0
        if available < units:
            shortfalls.append(Shortfall(sku_id, units, available))
    if shortfalls:
        return shortfalls
    for sku_id, units in requests.items():
        rows[sku_id].available_stock_units -= units
    session.flush()
    return []


def release(session: Session, distributor_id: str, requests: dict[str, int]) -> None:
    """Give back units taken by `allocate`, e.g. when the order system refuses the order."""
    if not requests:
        return
    rows = _locked_rows(session, distributor_id, list(requests))
    for sku_id, units in requests.items():
        if sku_id in rows:
            rows[sku_id].available_stock_units += units
    session.flush()
