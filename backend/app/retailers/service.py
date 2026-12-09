"""Retailers service: profile, preferences, distributor mapping and purchase history.

Retailer identity must come from the backend call session (ADR-003). Callers pass a
`retailer_id` taken from that session, never one supplied by a client or the model.
"""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.clock import Clock
from app.core.errors import AppError
from app.retailers.models import PurchaseHistory, Retailer, RetailerPreference
from app.retailers.schemas import (
    PurchaseSummary,
    RetailerContext,
    RetailerFacts,
    RetailerListItem,
    RetailerPreferences,
    RetailerProfile,
)


def _not_found(retailer_id: str) -> AppError:
    return AppError(
        "RETAILER_NOT_FOUND",
        "This retailer could not be found.",
        http_status=404,
        details={"retailer_id": retailer_id},
    )


def get_distributor_id(session: Session, retailer_id: str) -> str:
    """The retailer's mapped distributor: the only stock that applies to them (FR-10)."""
    distributor_id = session.scalar(
        select(Retailer.distributor_id).where(Retailer.retailer_id == retailer_id)
    )
    if distributor_id is None:
        raise _not_found(retailer_id)
    return distributor_id


def get_preferred_language(session: Session, retailer_id: str) -> str:
    """The workbook's preferred language, verbatim (e.g. "Hindi")."""
    language = session.scalar(
        select(RetailerPreference.preferred_language).where(
            RetailerPreference.retailer_id == retailer_id
        )
    )
    if language is None:
        raise _not_found(retailer_id)
    return language


def get_last_order_quantities(session: Session, retailer_id: str) -> dict[str, int]:
    """SKU -> last order quantity, for "same as last time" (one query)."""
    get_distributor_id(session, retailer_id)  # raises RETAILER_NOT_FOUND
    rows = session.execute(
        select(PurchaseHistory.sku_id, PurchaseHistory.last_order_quantity_units).where(
            PurchaseHistory.retailer_id == retailer_id
        )
    )
    return dict(rows.all())


def get_retailer_context(session: Session, retailer_id: str, clock: Clock) -> RetailerContext:
    """The full context bundle in two indexed queries (profile+preferences, history)."""
    row = session.execute(
        select(Retailer, RetailerPreference)
        .join(RetailerPreference, RetailerPreference.retailer_id == Retailer.retailer_id)
        .where(Retailer.retailer_id == retailer_id)
    ).one_or_none()
    if row is None:
        raise _not_found(retailer_id)
    retailer, pref = row

    today = clock.today()
    history = session.scalars(
        select(PurchaseHistory)
        .where(PurchaseHistory.retailer_id == retailer_id)
        .order_by(PurchaseHistory.sku_id)
    )
    return RetailerContext(
        retailer=RetailerProfile(
            retailer_id=retailer.retailer_id,
            display_name=retailer.retailer_name,
            city=retailer.city,
            state=retailer.state,
            preferred_language=retailer.preferred_language,
            outlet_type=retailer.outlet_type,
            segment=retailer.retailer_segment,
            estimated_monthly_sales_inr=retailer.estimated_monthly_sales_inr,
        ),
        distributor_id=retailer.distributor_id,
        preferences=RetailerPreferences(
            calling_window_start=pref.calling_window_start,
            calling_window_end=pref.calling_window_end,
            preferred_brands=list(pref.preferred_brands),
            purchase_frequency_days=pref.purchase_frequency_days,
            typical_order_value_inr=pref.typical_order_value_inr,
            cross_sell_opportunity=pref.cross_sell_opportunity,
            do_not_call=pref.do_not_call,
        ),
        purchase_history=[
            PurchaseSummary(
                sku_id=h.sku_id,
                last_order_date=h.order_date,
                last_order_quantity_units=h.last_order_quantity_units,
                previous_order_quantity_units=h.previous_order_quantity_units,
                average_monthly_quantity_units=h.average_monthly_quantity_units,
                days_since_last_order=(today - h.order_date).days,
            )
            for h in history
        ],
        as_of=today,
    )


def list_retailers(session: Session) -> list[RetailerListItem]:
    """Every retailer with its do-not-call flag, in workbook ID order, in one query."""
    rows = session.execute(
        select(Retailer, RetailerPreference.do_not_call)
        .join(RetailerPreference, RetailerPreference.retailer_id == Retailer.retailer_id)
        .order_by(Retailer.retailer_id)
    ).all()
    return [
        RetailerListItem(
            retailer_id=r.retailer_id,
            display_name=r.retailer_name,
            city=r.city,
            preferred_language=r.preferred_language,
            segment=r.retailer_segment,
            outlet_type=r.outlet_type,
            do_not_call=dnc,
        )
        for r, dnc in rows
    ]


def set_do_not_call(session: Session, retailer_id: str) -> None:
    """Record the retailer's request not to be called again (CS16). Never reverted here."""
    pref = session.get(RetailerPreference, retailer_id)
    if pref is None:
        raise _not_found(retailer_id)
    pref.do_not_call = True
    session.flush()


def retailer_facts(session: Session, retailer_ids: set[str]) -> dict[str, RetailerFacts]:
    """Segment, language and distributor for many retailers in one query (reports, M14)."""
    if not retailer_ids:
        return {}
    rows = session.scalars(select(Retailer).where(Retailer.retailer_id.in_(retailer_ids)))
    return {
        r.retailer_id: RetailerFacts(
            retailer_id=r.retailer_id,
            display_name=r.retailer_name,
            city=r.city,
            segment=r.retailer_segment,
            preferred_language=r.preferred_language,
            distributor_id=r.distributor_id,
        )
        for r in rows
    }
