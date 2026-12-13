"""The agent's tools: exactly the 20 in api_design §13, each a bounded backend operation.

Rules, enforced here and not by the prompt (ADR-001, NFR-27):
- Argument models forbid unknown fields. The model cannot send retailer_id or distributor_id;
  they come from the call session. The schemas shown to the model contain neither.
- Every call runs in a savepoint: a business error rolls back that call only.
- Every call is logged with name, validated arguments, result code and latency (NFR-35).
- Sales tools are refused while selling is paused (ADR-018) or stopped (abuse).
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from datetime import time as clock_time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.agent.llm import ToolSpec
from app.agent.models import Conversation, SuggestionLog, ToolCallLog
from app.agent.providers.common import portable_schema
from app.agent.sentiment import Level, SentimentTracker, Signals, Trigger
from app.campaigns import service as campaigns
from app.campaigns.schemas import AGENT_OUTCOMES, CallOutcome
from app.catalogue import service as catalogue
from app.core.clock import Clock
from app.core.errors import AppError
from app.core.ids import IdPrefix, new_id
from app.followups import service as followups
from app.followups.service import MarketInsightCategory
from app.inventory import service as inventory
from app.inventory.schemas import Availability
from app.language import service as language
from app.language.codes import LANGUAGE_CODES
from app.orders import service as orders
from app.orders.adapters import DistributorOrderAdapter
from app.orders.schemas import ComplaintItem, LineMode
from app.recommendations import service as recommendations
from app.retailers import service as retailers
from app.units import service as units
from app.units.schemas import ClarificationReason

SALES_TOOLS = frozenset(
    {
        "get_recommendations",
        "update_order_draft",
        "remove_order_item",
        "validate_order",
        "record_order_confirmation",
        "submit_order",
    }
)
PAUSE_BLOCKED_TOOLS = frozenset({"get_recommendations"})  # refused whenever IRRITATED or worse
STOP_BLOCKED_TOOLS = SALES_TOOLS  # refused once ABUSIVE: all sales activity stops
# Tools that reveal the retailer's history (directly, or through suggestions based on it).
# They need a confirmed identity; after a denial, sales tools are refused too (plan A-5).
HISTORY_TOOLS = frozenset(
    {"get_retailer_context", "get_recommendations", "register_order_complaint"}
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetRetailerContextArgs(_Strict):
    pass


class FindProductsArgs(_Strict):
    text: str = Field(min_length=1, max_length=200)


class ListProductsArgs(_Strict):
    pass


class SwitchLanguageArgs(_Strict):
    language: Literal[tuple(LANGUAGE_CODES)]  # type: ignore[valid-type]


class GetProductDetailsArgs(_Strict):
    sku_id: str = Field(min_length=1, max_length=16)


class GetRecommendationsArgs(_Strict):
    limit: int = Field(default=3, ge=1, le=5)
    include_cross_sell: bool = True


class RecordRecommendationResponseArgs(_Strict):
    sku_id: str = Field(min_length=1, max_length=16)
    response: Literal["ACCEPTED", "DECLINED"]


class CheckInventoryArgs(_Strict):
    sku_id: str = Field(min_length=1, max_length=16)
    requested_units: int | None = Field(default=None, ge=1)


class ResolveQuantityUnitArgs(_Strict):
    sku_id: str = Field(min_length=1, max_length=16)
    quantity_text: str | None = Field(default=None, max_length=200)
    quantity: float | None = None
    spoken_unit: str | None = Field(default=None, max_length=32)
    # Only a number the retailer said in their own words: anything else is ignored (ADR-007).
    retailer_stated_units_per_pack: int | None = Field(default=None, ge=1)
    utterance_complete: bool = True


class UpdateOrderDraftArgs(_Strict):
    sku_id: str = Field(min_length=1, max_length=16)
    quantity: int = Field(ge=1)
    selling_unit: str = Field(min_length=1, max_length=32)
    unit_resolution: str = Field(default="EXPLICIT", max_length=32)
    mode: Literal["SET", "ADD"] = "SET"


class RemoveOrderItemArgs(_Strict):
    sku_id: str = Field(min_length=1, max_length=16)


class ValidateOrderArgs(_Strict):
    pass


class RecordOrderConfirmationArgs(_Strict):
    pass


class SubmitOrderArgs(_Strict):
    pass


class ScheduleCallbackArgs(_Strict):
    reason: Literal["RETAILER_REQUEST", "BUSY_NOW", "NEEDS_TO_CHECK_STOCK"]
    after: clock_time | None = None  # "17:00": the earliest acceptable time (IST)
    at: datetime | None = None  # an exact time, with a time zone


class EscalateToHumanArgs(_Strict):
    reason_code: Literal[
        "PREVIOUS_ORDER_COMPLAINT",
        "HUMAN_REQUESTED",
        "UNSUPPORTED_REQUEST",
        "RETAILER_DISTRESSED",
        "ABUSIVE_LANGUAGE",
        "REPEATED_CLARIFICATION_FAILURE",
        "TOOL_FAILURE",
    ]
    summary: str = Field(min_length=1, max_length=1000)


class ReportedItem(_Strict):
    sku_id: str = Field(min_length=1, max_length=16)
    received_quantity: int | None = Field(default=None, ge=0, le=100000)  # what arrived
    expected_quantity: int | None = Field(default=None, ge=0, le=100000)  # what should have


class RegisterOrderComplaintArgs(_Strict):
    # From get_retailer_context's orders_placed_on_calls; None for an order in the history.
    order_id: str | None = Field(default=None, max_length=32)
    issue_type: Literal[
        "WRONG_QUANTITY", "WRONG_ITEM", "DAMAGED", "NOT_DELIVERED", "PRICE", "OTHER"
    ]
    items: list[ReportedItem] = Field(default_factory=list, max_length=20)
    description: str = Field(min_length=1, max_length=500)  # what the retailer says, neutrally


class SetDoNotCallArgs(_Strict):
    pass


class RecordMarketInsightArgs(_Strict):
    category: Literal["COMPETITOR_PROMOTION", "STOCK_SITUATION", "PRICE_FEEDBACK", "OTHER"]
    note: str = Field(min_length=1, max_length=500)


class EndCallArgs(_Strict):
    outcome: Literal[
        "ANSWERED",
        "CALLBACK_REQUESTED",
        "ORDER_SUBMITTED",
        "NO_ORDER",
        "COMPLAINT",
        "ESCALATED",
        "WRONG_PERSON",
        "DO_NOT_CALL",
        "DISCONNECTED",
    ]
    summary: str | None = Field(default=None, max_length=1000)
    order_id: str | None = Field(default=None, max_length=32)


class ReportSentimentArgs(_Strict):
    level: Literal["CALM", "IRRITATED", "ANGRY", "ABUSIVE"]
    trigger: Trigger = Trigger.OTHER
    # Accepted for the model's own reasoning, never stored or logged (NFR-50).
    note: str | None = Field(default=None, max_length=200)


_LEVELS = {
    "CALM": Level.CALM,
    "IRRITATED": Level.IRRITATED,
    "ANGRY": Level.ANGRY,
    "ABUSIVE": Level.ABUSIVE,
}


@dataclass
class ToolContext:
    session: Session
    clock: Clock
    conversation: Conversation
    tracker: SentimentTracker
    adapter: DistributorOrderAdapter
    turn_no: int
    signals: Signals | None  # the retailer's utterance this turn; None on the opening greeting
    utterance: str | None = None  # the retailer's words this turn: what a claim is checked against
    cross_sell_cooldown: bool = False
    correlation_id: str | None = None
    submitted_this_turn: bool = False
    language_switched: bool = False
    submitted_order: dict[str, Any] | None = None
    actions: list[str] = field(default_factory=list)  # names of successful sales actions

    @property
    def session_id(self) -> str:
        return self.conversation.session_id

    @property
    def retailer_id(self) -> str:
        return self.conversation.retailer_id

    def draft_id(self) -> str | None:
        return self.conversation.draft_id

    def ensure_draft(self) -> str:
        if self.conversation.draft_id is None:
            view = orders.create_draft(
                self.session, self.clock, self.retailer_id, call_session_id=self.session_id
            )
            self.conversation.draft_id = view.draft_id
            self.session.flush()
        return self.conversation.draft_id


@dataclass(frozen=True)
class ToolResult:
    name: str
    ok: bool
    code: str
    data: dict[str, Any]
    latency_ms: int
    retryable: bool = False  # a transient failure: the same call may succeed later (NFR-15)


@dataclass(frozen=True)
class ToolDef:
    spec: ToolSpec
    args: type[BaseModel]
    handler: Callable[[ToolContext, Any], dict[str, Any]]


def _json(model: BaseModel | dict) -> dict[str, Any]:
    if isinstance(model, BaseModel):
        return json.loads(model.model_dump_json())
    return json.loads(json.dumps(model, default=str))


def _sku_logs(ctx: ToolContext, sku_id: str) -> SuggestionLog | None:
    return ctx.session.scalar(
        select(SuggestionLog).where(
            SuggestionLog.session_id == ctx.session_id,
            SuggestionLog.sku_id == sku_id,
            SuggestionLog.status == "OFFERED",
        )
    )


# --- handlers -----------------------------------------------------------------------------


RECENT_ORDERS = 3


def _get_retailer_context(ctx: ToolContext, args: GetRetailerContextArgs) -> dict:
    context = retailers.get_retailer_context(ctx.session, ctx.retailer_id, ctx.clock)
    data = _json(context)
    # The model speaks product names, never SKU codes: name every product it is given.
    products = catalogue.get_products(ctx.session, {h.sku_id for h in context.purchase_history})
    for entry in data["purchase_history"]:
        product = products.get(entry["sku_id"])
        if product is not None:
            entry["product_name"] = product.product_name
            entry["pack_size"] = product.pack_size
    data["orders_placed_on_calls"] = [
        {
            "order_id": order.order_id,
            "submitted_on": order.submitted_at.date().isoformat(),
            "items": [
                {
                    "sku_id": item.sku_id,
                    "product_name": item.product_name,
                    "pack_size": item.pack_size,
                    "quantity": item.quantity,
                    "selling_unit": item.selling_unit,
                }
                for item in order.items
            ],
            "order_value_inr": str(order.order_value_inr),
        }
        for order in orders.recent_orders(ctx.session, ctx.retailer_id, RECENT_ORDERS)
    ]
    return data


def _list_products(ctx: ToolContext, args: ListProductsArgs) -> dict:
    """The catalogue as this retailer's distributor can supply it (no stock counts: the model
    checks a quantity with check_inventory)."""
    stock = inventory.get_distributor_stock(ctx.session, ctx.conversation.distributor_id)
    items = []
    for product in catalogue.list_products(ctx.session):
        check = stock.get(product.sku_id)
        in_stock = check is not None and check.availability == Availability.AVAILABLE
        items.append(
            {
                "sku_id": product.sku_id,
                "brand": product.brand,
                "product_name": product.product_name,
                "pack_size": product.pack_size,
                "category": product.category,
                "mrp_inr": str(product.mrp_inr),
                "in_stock": in_stock,
            }
        )
    return {"products": items}


def _switch_language(ctx: ToolContext, args: SwitchLanguageArgs) -> dict:
    if ctx.signals is None:
        raise AppError("NO_REQUEST", "The retailer has not asked for a language.")
    turn = language.request_language(
        ctx.session, ctx.clock, ctx.session_id, ctx.turn_no, args.language
    )
    if turn.unsupported:
        raise AppError(
            "LANGUAGE_NOT_SPOKEN",
            f"{turn.unsupported} cannot be spoken on this call. Offer Hindi or English.",
            details={"language": turn.unsupported},
        )
    ctx.language_switched = True
    current = turn.language.current
    return {"language": current, "instruction": f"Reply in {current} from now on."}


def _find_products(ctx: ToolContext, args: FindProductsArgs) -> dict:
    return _json(catalogue.find_products(ctx.session, args.text))


def _get_product_details(ctx: ToolContext, args: GetProductDetailsArgs) -> dict:
    product = catalogue.get_product(ctx.session, args.sku_id)
    # Billing price is for totals only (plan D-9 default): quote MRP and pack to the retailer.
    return {
        "sku_id": product.sku_id,
        "brand": product.brand,
        "product_name": product.product_name,
        "pack_size": product.pack_size,
        "selling_unit": product.selling_unit,
        "mrp_inr": str(product.mrp_inr),
        "moq_units": product.moq_units,
    }


def _get_recommendations(ctx: ToolContext, args: GetRecommendationsArgs) -> dict:
    return _json(_suggest(ctx, limit=args.limit, include_cross_sell=args.include_cross_sell))


def _suggest(ctx: ToolContext, *, limit: int, include_cross_sell: bool):
    # At most one cross-sell or upsell per call, across all requests (plan A-7).
    cross_offered = bool(
        ctx.session.scalar(
            select(func.count())
            .select_from(SuggestionLog)
            .where(
                SuggestionLog.session_id == ctx.session_id,
                SuggestionLog.kind.in_(["CROSS_SELL", "UPSELL"]),
            )
        )
    )
    draft_skus = frozenset()
    if ctx.draft_id() is not None:
        draft = orders.get_draft(ctx.session, ctx.draft_id())
        draft_skus = frozenset(line.sku_id for line in draft.lines)
    result = recommendations.get_recommendations(
        ctx.session,
        ctx.clock,
        ctx.retailer_id,
        limit=limit,
        include_cross_sell=include_cross_sell and not cross_offered,
        draft_skus=draft_skus,
        selling_paused=False,  # the pause is enforced by the tool layer before this call
        cross_sell_cooldown=ctx.cross_sell_cooldown,
    )
    for item in result.items:  # every suggestion is logged so its outcome can be measured
        ctx.session.add(
            SuggestionLog(
                suggestion_id=new_id(IdPrefix.SUGGESTION),
                session_id=ctx.session_id,
                retailer_id=ctx.retailer_id,
                sku_id=item.sku_id,
                kind=item.kind.value,
                reason_code=item.reason_code,
                status="OFFERED",
                created_at=ctx.clock.now(),
                updated_at=ctx.clock.now(),
            )
        )
    ctx.session.flush()
    return result


def _record_recommendation_response(
    ctx: ToolContext, args: RecordRecommendationResponseArgs
) -> dict:
    row = _sku_logs(ctx, args.sku_id)
    if row is None:
        raise AppError(
            "SUGGESTION_NOT_FOUND",
            "No open suggestion for that product.",
            http_status=404,
            details={"sku_id": args.sku_id},
        )
    row.status = "ACCEPTED" if args.response == "ACCEPTED" else "DECLINED"
    row.updated_at = ctx.clock.now()
    ctx.session.flush()
    return {"sku_id": args.sku_id, "status": row.status}


def _check_inventory(ctx: ToolContext, args: CheckInventoryArgs) -> dict:
    return _json(
        inventory.check_stock_for_retailer(
            ctx.session, ctx.retailer_id, args.sku_id, args.requested_units
        )
    )


def _pending_packs(ctx: ToolContext) -> dict[str, str]:
    return json.loads(ctx.conversation.pending_packs or "{}")


def _save_pending_packs(ctx: ToolContext, pending: dict[str, str]) -> None:
    ctx.conversation.pending_packs = json.dumps(pending)


def _resolve_quantity_unit(ctx: ToolContext, args: ResolveQuantityUnitArgs) -> dict:
    """The pack content is the retailer's to state: a number the model passes that the
    retailer did not say is ignored, and a box quantity without it stays open (ADR-007)."""
    claimed = args.retailer_stated_units_per_pack
    said = claimed is not None and units.retailer_said_pack_content(ctx.utterance, claimed)
    result = units.resolve_quantity_unit(
        ctx.session,
        ctx.retailer_id,
        args.sku_id,
        quantity_text=args.quantity_text,
        quantity=args.quantity,
        spoken_unit=args.spoken_unit,
        retailer_stated_units_per_pack=claimed if said else None,
        utterance_complete=args.utterance_complete,
    )
    if claimed is not None and not said:
        note = (
            f"The retailer did not say that a box holds {claimed}, so it was ignored. Ask "
            "how many pieces are in one box, in neutral words, and never suggest a number."
        )
        result = result.model_copy(update={"detail": {**result.detail, "claim_ignored": note}})
    pending = _pending_packs(ctx)
    if result.resolved:
        pending.pop(args.sku_id, None)
    elif result.reason_code == ClarificationReason.UNIT_MAPPING_NOT_FOUND:
        pending[args.sku_id] = str(result.detail.get("spoken_quantity", ""))
    if pending != _pending_packs(ctx):
        _save_pending_packs(ctx, pending)
    return _json(result)


def _update_order_draft(ctx: ToolContext, args: UpdateOrderDraftArgs) -> dict:
    if args.sku_id in _pending_packs(ctx):
        raise AppError(
            "PACK_SIZE_UNKNOWN",
            "The retailer asked for boxes and has not said how many pieces are in one. Ask "
            "them, in neutral words, then call resolve_quantity_unit with their answer. Never "
            "assume or suggest a number.",
        )
    draft_id = ctx.ensure_draft()
    current = orders.get_draft(ctx.session, draft_id)
    view = orders.upsert_line(
        ctx.session,
        ctx.clock,
        draft_id,
        sku_id=args.sku_id,
        quantity=args.quantity,
        selling_unit=args.selling_unit,
        unit_resolution=args.unit_resolution,
        mode=LineMode(args.mode),
        expected_version=current.version,
    )
    ctx.conversation.read_back_version = None  # any change needs a fresh read-back (ADR-004)
    ctx.actions.append("update_order_draft")
    return _json(view)


def _remove_order_item(ctx: ToolContext, args: RemoveOrderItemArgs) -> dict:
    draft_id = ctx.draft_id()
    if draft_id is None:
        raise AppError("DRAFT_NOT_FOUND", "There is no order yet.", http_status=404)
    current = orders.get_draft(ctx.session, draft_id)
    view = orders.remove_line(
        ctx.session, ctx.clock, draft_id, args.sku_id, expected_version=current.version
    )
    ctx.conversation.read_back_version = None
    ctx.actions.append("remove_order_item")
    return _json(view)


def _validate_order(ctx: ToolContext, args: ValidateOrderArgs) -> dict:
    draft_id = ctx.draft_id()
    if draft_id is None:
        raise AppError("EMPTY_DRAFT", "Add at least one product before validating.")
    current = orders.get_draft(ctx.session, draft_id)
    result = orders.validate_draft(
        ctx.session, ctx.clock, draft_id, expected_version=current.version
    )
    # The version the retailer will be asked to confirm is the one just read back.
    ctx.conversation.read_back_version = result.draft_version if result.valid else None
    data = _json(result)
    if result.valid and _may_suggest(ctx):
        suggestions = _suggest(ctx, limit=AUTO_SUGGESTIONS, include_cross_sell=True).items
        if suggestions:
            products = catalogue.get_products(ctx.session, {s.sku_id for s in suggestions})
            data["suggestions"] = [
                {
                    "sku_id": s.sku_id,
                    "product_name": s.product_name,
                    "pack_size": products[s.sku_id].pack_size,
                    "kind": s.kind.value,
                    "reason": s.reason,
                }
                for s in suggestions
            ]
    return data


AUTO_SUGGESTIONS = 2  # one replenishment and, where there is one, one cross-sell (plan A-7)


def _may_suggest(ctx: ToolContext) -> bool:
    """Suggestions ride on the first read-back of the call, decided here rather than left to
    the model (ADR-006 amendment, 2026-12-09): only once, only to a confirmed and calm
    retailer, and never on a call with a complaint."""
    state = ctx.tracker.state
    if ctx.conversation.identity != "CONFIRMED" or state.level != Level.CALM:
        return False
    if state.selling_paused:
        return False
    already = ctx.session.scalar(
        select(SuggestionLog.suggestion_id)
        .where(SuggestionLog.session_id == ctx.session_id)
        .limit(1)
    )
    if already is not None:
        return False
    return not followups.has_escalation(ctx.session, ctx.session_id, "PREVIOUS_ORDER_COMPLAINT")


def _record_order_confirmation(ctx: ToolContext, args: RecordOrderConfirmationArgs) -> dict:
    draft_id = ctx.draft_id()
    if draft_id is None or ctx.conversation.read_back_version is None:
        raise AppError(
            "NOT_READ_BACK", "Read the order back to the retailer first.", http_status=409
        )
    version = ctx.conversation.read_back_version
    signals = ctx.signals
    # Confirmation must come from a clear, calm "yes" to the read-back in this turn (ADR-018,
    # FR-13). An annoyed or sarcastic yes is not confirmation, and neither is a yes while upset.
    explicit = bool(signals and signals.affirmative and not signals.annoyed_affirmative)
    if not explicit or ctx.tracker.state.level != Level.CALM:
        raise AppError(
            "CONFIRMATION_NOT_EXPLICIT",
            "The retailer has not clearly confirmed. Read the order back and ask.",
            http_status=409,
        )
    view = orders.confirm_draft(ctx.session, ctx.clock, draft_id, expected_version=version)
    ctx.conversation.read_back_version = None
    ctx.actions.append("record_order_confirmation")
    return _json(view)


def _submit_order(ctx: ToolContext, args: SubmitOrderArgs) -> dict:
    draft_id = ctx.draft_id()
    if draft_id is None:
        raise AppError("EMPTY_DRAFT", "There is no order to submit.")
    # Same-key retries while the order system does not answer (M12); the key is made by the
    # backend from the draft version, never by the model.
    result = orders.submit_with_retries(ctx.session, ctx.clock, ctx.adapter, draft_id)
    ctx.conversation.last_submit_status = result.status
    if result.status == "SUBMITTED":
        ctx.submitted_this_turn = True
        ctx.submitted_order = _json(result.order)
        ctx.actions.append("submit_order")
        ctx.conversation.draft_id = None  # the next order starts a fresh draft
    elif result.status == "PENDING":
        # The order may already be with the distributor: a person follows it up, and the
        # backend keeps retrying with the same key. Nothing is said to be placed.
        if not followups.has_escalation(ctx.session, ctx.session_id, "ORDER_SUBMISSION_PENDING"):
            followups.create_escalation(
                ctx.session,
                ctx.clock,
                session_id=ctx.session_id,
                reason_code="ORDER_SUBMISSION_PENDING",
                summary="The retailer confirmed the order, but the order system did not answer. "
                "It is being retried; please make sure it was placed once.",
            )
        data = _json(result)
        data["instruction"] = (
            "Tell the retailer the order is noted and will be confirmed shortly. Do not say it "
            "is placed. Do not ask them to repeat it."
        )
        return data
    return _json(result)


def _schedule_callback(ctx: ToolContext, args: ScheduleCallbackArgs) -> dict:
    view = followups.schedule_callback(
        ctx.session,
        ctx.clock,
        session_id=ctx.session_id,
        reason=args.reason,
        after=args.after,
        at=args.at,
    )
    return _json(view)


def _register_order_complaint(ctx: ToolContext, args: RegisterOrderComplaintArgs) -> dict:
    """The complaint is recorded and a person follows up; the call goes on (ADR-022)."""
    skus = {item.sku_id for item in args.items}
    unknown = skus - set(catalogue.get_products(ctx.session, skus))
    if unknown:
        raise AppError("UNKNOWN_SKU", "That product is not in the catalogue.")
    history = retailers.get_last_order_quantities(ctx.session, ctx.retailer_id)
    complaint = orders.register_complaint(
        ctx.session,
        ctx.clock,
        retailer_id=ctx.retailer_id,
        call_session_id=ctx.session_id,
        order_id=args.order_id,
        issue_type=args.issue_type,
        items=[
            ComplaintItem(
                sku_id=item.sku_id,
                ordered_quantity=history.get(item.sku_id),
                received_quantity=item.received_quantity,
                expected_quantity=item.expected_quantity,
            )
            for item in args.items
        ],
        description=args.description,
    )
    followups.create_escalation(
        ctx.session,
        ctx.clock,
        session_id=ctx.session_id,
        reason_code="PREVIOUS_ORDER_COMPLAINT",
        summary=f"Complaint {complaint.complaint_id} ({complaint.issue_type}): "
        f"{complaint.description}"[:1000],
    )
    data = _json(complaint)
    data["next"] = (
        "Tell the retailer the complaint is noted and a person will follow up. Do not promise "
        "a refund, replacement or date. Then carry on with the call."
    )
    return data


def _escalate_to_human(ctx: ToolContext, args: EscalateToHumanArgs) -> dict:
    if args.reason_code == "PREVIOUS_ORDER_COMPLAINT" and not orders.has_complaint(
        ctx.session, ctx.session_id
    ):
        raise AppError(
            "REGISTER_COMPLAINT_FIRST",
            "Look up the earlier order, ask what was wrong, then call register_order_complaint.",
        )
    if args.reason_code == "ABUSIVE_LANGUAGE" and not ctx.conversation.abuse_escalated:
        raise AppError("CALL_CONTINUES", "Carry on with the call; do not hand it over for this.")
    view = followups.create_escalation(
        ctx.session,
        ctx.clock,
        session_id=ctx.session_id,
        reason_code=args.reason_code,
        summary=args.summary,
    )
    return _json(view)


def _set_do_not_call(ctx: ToolContext, args: SetDoNotCallArgs) -> dict:
    return _json(followups.mark_do_not_call(ctx.session, ctx.clock, session_id=ctx.session_id))


def _record_market_insight(ctx: ToolContext, args: RecordMarketInsightArgs) -> dict:
    view = followups.record_market_insight(
        ctx.session,
        ctx.clock,
        session_id=ctx.session_id,
        category=MarketInsightCategory(args.category),
        note=args.note,
    )
    return _json(view)


def _end_call(ctx: ToolContext, args: EndCallArgs) -> dict:
    # A rude turn never ends the call by itself (ADR-018 amendment).
    if (
        ctx.signals is not None
        and ctx.signals.abuse
        and not ctx.conversation.abuse_escalated
        and not followups.has_escalation(ctx.session, ctx.session_id, "HUMAN_REQUESTED")
    ):
        raise AppError("CALL_CONTINUES", "Do not end the call for this; carry on politely.")
    outcome = CallOutcome(args.outcome)
    if outcome not in AGENT_OUTCOMES:
        raise AppError("INVALID_OUTCOME", "That outcome cannot be recorded.", http_status=422)
    # The order ID comes from the backend, never from the model (ADR-001): a model that
    # misquotes or invents one cannot attach a false order to the call record.
    submitted = orders.order_ids_for_call(ctx.session, ctx.session_id)
    if args.order_id is not None and args.order_id not in submitted:
        raise AppError("UNKNOWN_ORDER", "That order was not submitted in this call.")
    order_id = args.order_id
    if outcome == CallOutcome.ORDER_SUBMITTED:
        if not submitted:
            raise AppError(
                "NO_ORDER_SUBMITTED", "No order was submitted in this call.", http_status=409
            )
        order_id = order_id or submitted[-1]
    view = campaigns.complete_session(
        ctx.session,
        ctx.clock,
        ctx.session_id,
        outcome=outcome,
        summary=args.summary,
        order_id=order_id,
    )
    ctx.conversation.ended = True
    return _json(view)


def _report_sentiment(ctx: ToolContext, args: ReportSentimentArgs) -> dict:
    change = ctx.tracker.observe_model_report(_LEVELS[args.level], (args.trigger.value,))
    return {
        "call_sentiment": change.current.name,
        "selling_paused": ctx.tracker.state.selling_paused,
        "apology_due": ctx.tracker.apology_due(),
        "options_due": ctx.tracker.options_due(),
        "call_continues": change.current == Level.ABUSIVE and not ctx.conversation.abuse_escalated,
    }


TOOLS: dict[str, ToolDef] = {}


def _tool(
    name: str, description: str, args: type[BaseModel], handler: Callable[[ToolContext, Any], dict]
) -> None:
    # Portable schema for every provider; the strict model still validates (ADR-019).
    schema = portable_schema(args.model_json_schema())
    TOOLS[name] = ToolDef(ToolSpec(name, description, schema), args, handler)


_tool(
    "get_retailer_context",
    "Retailer profile, preferences and purchase history.",
    GetRetailerContextArgs,
    _get_retailer_context,
)
_tool(
    "find_products",
    "Find products from what the retailer said. Several matches means ask.",
    FindProductsArgs,
    _find_products,
)
_tool(
    "list_products",
    "Every product this retailer's distributor sells: name, pack, MRP and whether it is in "
    "stock. Use when the retailer asks what you have.",
    ListProductsArgs,
    _list_products,
)
_tool(
    "get_product_details",
    "Product name, pack size, unit and MRP.",
    GetProductDetailsArgs,
    _get_product_details,
)
_tool(
    "get_recommendations",
    "Products to suggest, already checked against stock. At most one "
    "cross-sell. Not allowed while the retailer is upset.",
    GetRecommendationsArgs,
    _get_recommendations,
)
_tool(
    "record_recommendation_response",
    "Record whether the retailer accepted or declined a suggestion.",
    RecordRecommendationResponseArgs,
    _record_recommendation_response,
)
_tool(
    "check_inventory",
    "Stock for this retailer's distributor.",
    CheckInventoryArgs,
    _check_inventory,
)
_tool(
    "resolve_quantity_unit",
    "Turn what the retailer said into a quantity in the product's selling unit. Asks for "
    "clarification when unclear. For boxes, cartons or peti, pass the pieces per box only if "
    "the retailer said that number themselves; otherwise leave it out and ask them.",
    ResolveQuantityUnitArgs,
    _resolve_quantity_unit,
)
_tool(
    "update_order_draft",
    "Set or add a product line. Mode ADD only if the retailer asked for more.",
    UpdateOrderDraftArgs,
    _update_order_draft,
)
_tool(
    "remove_order_item",
    "Remove a product line from the order.",
    RemoveOrderItemArgs,
    _remove_order_item,
)
_tool(
    "validate_order",
    "Check the order against stock and prices, ready for read-back. May return "
    "suggestions to mention with the read-back.",
    ValidateOrderArgs,
    _validate_order,
)
_tool(
    "record_order_confirmation",
    "Record the retailer's clear yes to the read-back.",
    RecordOrderConfirmationArgs,
    _record_order_confirmation,
)
_tool(
    "submit_order",
    "Submit the confirmed order. Only after a confirmation.",
    SubmitOrderArgs,
    _submit_order,
)
_tool(
    "schedule_callback",
    "Book a callback at a time the retailer chooses, inside their calling window.",
    ScheduleCallbackArgs,
    _schedule_callback,
)
_tool(
    "register_order_complaint",
    "Record a complaint about an earlier order, after looking the order up with "
    "get_retailer_context and asking the retailer what was wrong. A person follows up.",
    RegisterOrderComplaintArgs,
    _register_order_complaint,
)
_tool(
    "escalate_to_human",
    "Hand the call to a person, with a neutral summary.",
    EscalateToHumanArgs,
    _escalate_to_human,
)
_tool(
    "set_do_not_call",
    "The retailer asked not to be called again.",
    SetDoNotCallArgs,
    _set_do_not_call,
)
_tool(
    "record_market_insight",
    "Note a market signal, such as a competitor promotion. Never an order.",
    RecordMarketInsightArgs,
    _record_market_insight,
)
_tool(
    "switch_language",
    "The retailer asked to talk in another language, in any words or script. Switches the "
    "call's language; reply in it from then on.",
    SwitchLanguageArgs,
    _switch_language,
)
_tool("end_call", "Close the conversation with its outcome.", EndCallArgs, _end_call)
_tool(
    "report_sentiment",
    "Report how the retailer seems to be feeling. Can raise the level, never lower it.",
    ReportSentimentArgs,
    _report_sentiment,
)

assert len(TOOLS) == 21, "api_design §13 defines exactly 21 tools"


def tool_specs() -> list[ToolSpec]:
    return [definition.spec for definition in TOOLS.values()]


def execute(ctx: ToolContext, name: str, raw_arguments: dict[str, Any]) -> ToolResult:
    """Run one tool call safely and log it once. Never raises: the outcome is a result the
    model can read (business errors are codes, not exceptions)."""
    started = time.perf_counter()
    ok, code, data, validated, retryable = _dispatch(ctx, name, raw_arguments)
    latency = int((time.perf_counter() - started) * 1000)
    ctx.session.add(
        ToolCallLog(
            call_id=new_id(IdPrefix.TOOL_CALL),
            session_id=ctx.session_id,
            turn_no=ctx.turn_no,
            tool_name=name,
            arguments=json.dumps(
                _json(validated) if validated is not None else {}, ensure_ascii=False
            ),
            result_code=code,
            latency_ms=latency,
            correlation_id=ctx.correlation_id,
            created_at=ctx.clock.now(),
        )
    )
    return ToolResult(name, ok, code, data, latency, retryable)


def _dispatch(ctx: ToolContext, name: str, raw_arguments: dict[str, Any]):
    definition = TOOLS.get(name)
    if definition is None:
        return False, "TOOL_UNAVAILABLE", {}, None, False
    if ctx.conversation.ended:
        return False, "CALL_ALREADY_ENDED", {}, None, False
    if ctx.conversation.identity == "DENIED" and name in HISTORY_TOOLS | SALES_TOOLS:
        return False, "IDENTITY_DENIED", {}, None, False
    if ctx.conversation.identity != "CONFIRMED" and name in HISTORY_TOOLS:
        return False, "IDENTITY_NOT_CONFIRMED", {}, None, False
    if ctx.conversation.abuse_escalated and name in STOP_BLOCKED_TOOLS:
        return False, "SELLING_STOPPED", {}, None, False
    if ctx.tracker.state.selling_paused and name in PAUSE_BLOCKED_TOOLS:
        return False, "SELLING_PAUSED", {}, None, False
    try:
        args = definition.args.model_validate(raw_arguments or {})
    except ValidationError as exc:
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        return False, "INVALID_ARGUMENTS", {"fields": fields}, None, False
    try:
        with ctx.session.begin_nested():  # the call succeeds or changes nothing
            data = definition.handler(ctx, args)
        return True, "OK", data, args, False
    except AppError as exc:
        return False, exc.code, {"message": exc.message, **exc.details}, args, exc.retryable


def pause_suggestions(session: Session, clock: Clock, session_id: str) -> int:
    """Suggestions on the table when selling pauses are recorded as declined (ADR-018)."""
    rows = session.scalars(
        select(SuggestionLog).where(
            SuggestionLog.session_id == session_id, SuggestionLog.status == "OFFERED"
        )
    ).all()
    for row in rows:
        row.status = "PAUSED_DECLINED"
        row.updated_at = clock.now()
    session.flush()
    return len(rows)
