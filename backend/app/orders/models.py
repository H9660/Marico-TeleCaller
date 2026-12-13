"""Order tables, owned by the orders module (ADR-004, ADR-005, ADR-016).

Retailer, distributor and SKU IDs carry no foreign keys to other modules' tables (module
boundaries); the service checks them through those modules' services.
"""

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Integer, Numeric, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.orders.state import DraftStatus

_STATUS_SQL = ", ".join(f"'{s.value}'" for s in DraftStatus)


class OrderDraft(Base):
    __tablename__ = "order_drafts"
    __table_args__ = (
        CheckConstraint("version >= 1", name="version_positive"),
        CheckConstraint(f"status IN ({_STATUS_SQL})", name="status_known"),
    )

    draft_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    distributor_id: Mapped[str] = mapped_column(String(16))
    call_session_id: Mapped[str | None] = mapped_column(String(64))  # sessions arrive in M7
    status: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    # The confirmation that was last given (history is kept in order_confirmations).
    confirmation_id: Mapped[str | None] = mapped_column(String(32))
    failure_code: Mapped[str | None] = mapped_column(String(48))
    cancel_reason: Mapped[str | None] = mapped_column(String(48))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OrderDraftLine(Base):
    __tablename__ = "order_draft_lines"
    __table_args__ = (CheckConstraint("quantity > 0", name="quantity_positive"),)

    draft_id: Mapped[str] = mapped_column(
        ForeignKey("order_drafts.draft_id", ondelete="CASCADE"), primary_key=True
    )
    sku_id: Mapped[str] = mapped_column(String(16), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer)
    selling_unit: Mapped[str] = mapped_column(String(32))
    unit_resolution: Mapped[str] = mapped_column(String(32))


class Confirmation(Base):
    """One explicit read-back confirmation of one draft version (ADR-005)."""

    __tablename__ = "order_confirmations"

    confirmation_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    draft_id: Mapped[str] = mapped_column(
        ForeignKey("order_drafts.draft_id", ondelete="CASCADE"), index=True
    )
    draft_version: Mapped[int] = mapped_column(Integer)
    confirmed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Order(Base):
    """A submitted order. At most one per draft and per idempotency key (NFR-13)."""

    __tablename__ = "orders"
    __table_args__ = (CheckConstraint("order_value_inr >= 0", name="value_non_negative"),)

    order_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    draft_id: Mapped[str] = mapped_column(ForeignKey("order_drafts.draft_id"), unique=True)
    confirmation_id: Mapped[str] = mapped_column(ForeignKey("order_confirmations.confirmation_id"))
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True)
    retailer_id: Mapped[str] = mapped_column(String(16))
    distributor_id: Mapped[str] = mapped_column(String(16))
    order_value_inr: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    distributor_ack_id: Mapped[str] = mapped_column(String(64))
    record: Mapped[dict[str, Any]] = mapped_column(JSON)  # the canonical OrderRecord
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # "DISPUTED" once the retailer complained about it. `record` is never changed: it is what
    # the retailer confirmed and the distributor received (ADR-022).
    complaint_status: Mapped[str | None] = mapped_column(String(16))


class OrderComplaint(Base):
    """What a retailer says was wrong with an earlier order: their claim, for a person to
    resolve. It changes no stock and no order line (ADR-022)."""

    __tablename__ = "order_complaints"

    complaint_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    retailer_id: Mapped[str] = mapped_column(String(16), index=True)
    # None when the earlier order is from before this system (the purchase history).
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.order_id"))
    call_session_id: Mapped[str] = mapped_column(String(64))
    issue_type: Mapped[str] = mapped_column(String(32))
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON)  # ComplaintItem, one per product
    description: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16))  # OPEN
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
