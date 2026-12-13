"""Order DTOs: drafts, validation results, confirmations, the canonical order record (C-4)."""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PRICE_BASIS = "DISTRIBUTOR_BILLING_PRICE_INR"
RECORD_SCHEMA_VERSION = "1.0"


class LineMode(StrEnum):
    SET = "SET"  # the line quantity becomes this (default, FR-11)
    ADD = "ADD"  # the retailer explicitly asked for more


class DraftLine(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku_id: str
    quantity: int
    selling_unit: str
    unit_resolution: str


class DraftView(BaseModel):
    model_config = ConfigDict(frozen=True)

    draft_id: str
    retailer_id: str
    distributor_id: str
    call_session_id: str | None = None
    status: str
    version: int
    failure_code: str | None = None
    cancel_reason: str | None = None
    lines: list[DraftLine] = Field(default_factory=list)


class LineError(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku_id: str | None
    code: str
    detail: dict[str, Any] = Field(default_factory=dict)


class ValidationResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    valid: bool
    draft_version: int
    status: str
    errors: list[LineError] = Field(default_factory=list)
    order_value_inr: Decimal | None = None
    price_basis: str = PRICE_BASIS
    inventory_checked_at: datetime


class ConfirmationView(BaseModel):
    model_config = ConfigDict(frozen=True)

    confirmation_id: str
    draft_id: str
    draft_version: int
    status: Literal["CONFIRMED"] = "CONFIRMED"
    confirmed_at: datetime


class RecordItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    sku_id: str
    product_name: str
    pack_size: str
    quantity: int
    selling_unit: str
    unit_price_inr: Decimal
    line_value_inr: Decimal
    unit_resolution: str


class RecordConfirmation(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["CONFIRMED"] = "CONFIRMED"
    confirmation_id: str
    draft_version: int
    confirmed_at: datetime


class OrderRecord(BaseModel):
    """The structured order the distributor integration receives (ADR-016, FR-13)."""

    model_config = ConfigDict(frozen=True)

    schema_version: Literal["1.0"] = RECORD_SCHEMA_VERSION
    order_id: str
    retailer_id: str
    distributor_id: str
    call_session_id: str | None = None
    items: list[RecordItem]
    order_value_inr: Decimal
    price_basis: str = PRICE_BASIS
    confirmation: RecordConfirmation
    submitted_at: datetime
    delivery_date: date | None = None  # not captured yet (plan D-3)


class ComplaintItem(BaseModel):
    """One product in a complaint. `ordered_quantity` is the backend's; the other two are the
    retailer's claim."""

    model_config = ConfigDict(frozen=True)

    sku_id: str
    ordered_quantity: int | None = None
    received_quantity: int | None = None
    expected_quantity: int | None = None


class ComplaintView(BaseModel):
    model_config = ConfigDict(frozen=True)

    complaint_id: str
    order_id: str | None
    issue_type: str
    items: list[ComplaintItem]
    description: str
    status: str
    created_at: datetime


class OrderSummary(OrderRecord):
    """An order as the Orders page lists it: the record the distributor received, plus whether
    the retailer has complained about it (ADR-022). The record itself never carries the status."""

    complaint_status: str | None = None  # "DISPUTED" once a complaint is registered


class SubmitResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    status: Literal["SUBMITTED", "FAILED", "PENDING"]  # PENDING: unanswered, retried later
    order: OrderRecord | None = None
    failure_code: str | None = None
    detail: dict[str, Any] = Field(default_factory=dict)
