"""Retailer context returned by the retailers service (FR-02, NFR-04)."""

from datetime import date, time

from pydantic import BaseModel, ConfigDict


class RetailerProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    retailer_id: str
    display_name: str
    city: str
    state: str
    preferred_language: str  # workbook value, e.g. "Hindi"
    outlet_type: str
    segment: str
    estimated_monthly_sales_inr: int


class RetailerPreferences(BaseModel):
    model_config = ConfigDict(frozen=True)

    calling_window_start: time
    calling_window_end: time
    preferred_brands: list[str]
    purchase_frequency_days: int
    typical_order_value_inr: int
    cross_sell_opportunity: str
    do_not_call: bool


class PurchaseSummary(BaseModel):
    """One retailer-SKU history row. A signal for recommendations, not proof of stock."""

    model_config = ConfigDict(frozen=True)

    sku_id: str
    last_order_date: date
    last_order_quantity_units: int
    previous_order_quantity_units: int
    average_monthly_quantity_units: int
    days_since_last_order: int  # today - last_order_date (D-4), not the workbook column


class RetailerContext(BaseModel):
    """Everything the agent and recommendations may know about a retailer.

    Deliberately excludes `synthetic_contact_id`: dialling is a campaigns/telephony
    concern and contact identifiers never go to the language model.
    """

    model_config = ConfigDict(frozen=True)

    retailer: RetailerProfile
    distributor_id: str
    preferences: RetailerPreferences
    purchase_history: list[PurchaseSummary]
    as_of: date


class RetailerListItem(BaseModel):
    """One row of the retailer picker (browser demo calls, M11)."""

    model_config = ConfigDict(frozen=True)

    retailer_id: str
    display_name: str
    city: str
    preferred_language: str
    segment: str
    outlet_type: str
    do_not_call: bool


class RetailerFacts(BaseModel):
    """What reports group and filter by (M14)."""

    model_config = ConfigDict(frozen=True)

    retailer_id: str
    display_name: str
    city: str
    segment: str
    preferred_language: str
    distributor_id: str
