"""The agent orchestrator: one conversation turn, end to end (plan M8, ADR-001, ADR-018).

A turn:
1. Record what the retailer said; read the deterministic sentiment signals.
2. Build the policy context (rules, the state of this call, the order so far).
3. Ask the model for its next step, up to a step limit and a time limit. It can call tools.
   Each tool is validated and enforced by the backend (tools.py).
4. Apply the guardrails to the reply (guardrails.py).
5. Apply the policy effects: pause suggestions when upset, escalate on abuse, escalate after
   repeated tool failures.
6. Save the conversation state, so the next turn starts from the same place.

If the model fails or runs out of time, the retailer hears a controlled fallback (NFR-44).
"""

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import guardrails
from app.agent.llm import LLM, LLMError, LLMStep, LLMTimeout, Message, ToolCalls
from app.agent.models import (
    Conversation,
    ConversationTurn,
    SentimentEvent,
    SuggestionLog,
    ToolCallLog,
    turns_newest_first,
)
from app.agent.policy import (
    POLICY_PROMPT,
    context_block,
    language_instructions,
    state_instructions,
)
from app.agent.sentiment import (
    Level,
    SentimentChange,
    SentimentState,
    SentimentTracker,
    Signals,
    SignalSource,
    detect_signals,
    is_apology,
)
from app.agent.tools import ToolContext, ToolResult, execute, pause_suggestions, tool_specs
from app.campaigns import service as campaigns
from app.campaigns.schemas import CallOutcome
from app.catalogue import service as catalogue
from app.core.clock import Clock
from app.core.errors import AppError
from app.core.ids import IdPrefix, new_id
from app.followups import service as followups
from app.language import service as language
from app.language.agreement import Heard, language_to_reply_in
from app.language.manager import Classifier, SpeechLanguage
from app.language.schemas import LanguageTurn, LanguageView
from app.language.turn_log import TurnLanguage, log_turn
from app.orders import service as orders
from app.orders.adapters import DistributorOrderAdapter
from app.orders.schemas import DraftView, OrderRecord
from app.retailers import service as retailers

# The controlled fallback (NFR-44), in the call's language. The texts other than Hindi and
# English need review by native speakers.
FALLBACK_REPLIES = {
    "Hindi": (
        "Maaf kijiye, abhi thodi takneeki dikkat aayi hai. Kya aap ek baar phir bata sakte hain?"
    ),
    "English": "Sorry, there was a small technical problem. Could you please say that again?",
    "Tamil": "மன்னிக்கவும், ஒரு சிறிய தொழில்நுட்பக் கோளாறு. தயவுசெய்து மீண்டும் ஒருமுறை சொல்ல முடியுமா?",
    "Telugu": "క్షమించండి, చిన్న సాంకేతిక సమస్య వచ్చింది. దయచేసి మరోసారి చెప్పగలరా?",
    "Kannada": "ಕ್ಷಮಿಸಿ, ಸಣ್ಣ ತಾಂತ್ರಿಕ ತೊಂದರೆ ಆಯಿತು. ದಯವಿಟ್ಟು ಇನ್ನೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?",
    "Malayalam": "ക്ഷമിക്കണം, ഒരു ചെറിയ സാങ്കേതിക പ്രശ്നം ഉണ്ടായി. ദയവായി ഒന്നുകൂടി പറയാമോ?",
    "Marathi": "माफ करा, थोडी तांत्रिक अडचण आली. कृपया पुन्हा एकदा सांगाल का?",
    "Gujarati": "માફ કરશો, થોડી ટેકનિકલ તકલીફ આવી. કૃપા કરીને ફરી એક વાર કહેશો?",
    "Bengali": "দুঃখিত, একটু প্রযুক্তিগত সমস্যা হয়েছে। দয়া করে আরেকবার বলবেন?",
    "Odia": "କ୍ଷମା କରିବେ, ଟିକେ ବୈଷୟିକ ଅସୁବିଧା ହେଲା। ଦୟାକରି ଆଉ ଥରେ କହିବେ କି?",
}
FALLBACK_REPLY = FALLBACK_REPLIES["Hindi"]
# When the model has failed on consecutive turns, the call is handed to a person and closed
# politely in the call's language (M12, NFR-44). Texts other than Hindi and English need
# review by native speakers.
TECHNICAL_GOODBYES = {
    "Hindi": ("माफ़ कीजिए, अभी तकनीकी दिक्कत आ रही है। हमारे सहयोगी आपको जल्द ही कॉल करेंगे। धन्यवाद।"),
    "English": (
        "Sorry, we are having technical trouble. A colleague will call you back shortly. Thank you."
    ),
    "Tamil": "மன்னிக்கவும், தொழில்நுட்பக் கோளாறு உள்ளது. எங்கள் சக ஊழியர் விரைவில் உங்களை அழைப்பார். நன்றி.",
    "Telugu": "క్షమించండి, సాంకేతిక సమస్య ఉంది. మా సహోద్యోగి త్వరలో మీకు కాల్ చేస్తారు. ధన్యవాదాలు.",
    "Kannada": "ಕ್ಷಮಿಸಿ, ತಾಂತ್ರಿಕ ತೊಂದರೆ ಇದೆ. ನಮ್ಮ ಸಹೋದ್ಯೋಗಿ ಶೀಘ್ರದಲ್ಲೇ ನಿಮಗೆ ಕರೆ ಮಾಡುತ್ತಾರೆ. ಧನ್ಯವಾದಗಳು.",
    "Malayalam": "ക്ഷമിക്കണം, സാങ്കേതിക പ്രശ്നമുണ്ട്. ഞങ്ങളുടെ സഹപ്രവർത്തകൻ ഉടൻ നിങ്ങളെ വിളിക്കും. നന്ദി.",
    "Marathi": "माफ करा, तांत्रिक अडचण येत आहे. आमचे सहकारी लवकरच तुम्हाला फोन करतील. धन्यवाद.",
    "Gujarati": "માફ કરશો, ટેકનિકલ તકલીફ છે. અમારા સહકાર્યકર ટૂંક સમયમાં તમને ફોન કરશે. આભાર.",
    "Bengali": "দুঃখিত, প্রযুক্তিগত সমস্যা হচ্ছে। আমাদের একজন সহকর্মী শীঘ্রই আপনাকে ফোন করবেন। ধন্যবাদ।",
    "Odia": "କ୍ଷମା କରିବେ, ବୈଷୟିକ ଅସୁବିଧା ହେଉଛି। ଆମର ସହକର୍ମୀ ଶୀଘ୍ର ଆପଣଙ୍କୁ ଫୋନ କରିବେ। ଧନ୍ୟବାଦ।",
}
# Abuse closes the call only when it keeps happening: one rude line may be banter or meant for
# someone else in the shop (ADR-018 amendment).
ABUSIVE_TURNS_BEFORE_CLOSING = 3
ESCALATE_AFTER_FALLBACKS = 3  # consecutive turns answered with the fallback, greeting included
MODEL_RETRY_BACKOFF_S = 0.3  # one retry of a transient provider failure (429, 5xx)
MAX_STEPS = 6
HISTORY_TURNS = 12
ESCALATE_AFTER_TOOL_FAILURES = 3
ESCALATE_AFTER_CLARIFICATIONS = 3
_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="llm")


@dataclass(frozen=True)
class TurnResult:
    reply: str
    fallback_used: bool
    guard_reason: str | None
    state: str
    sentiment_level: str
    selling_paused: bool
    ended: bool
    tool_calls: tuple[ToolResult, ...]
    submitted_order: OrderRecord | None
    draft: DraftView | None
    language: str  # the language of this reply and the next turn (LLM prompt, TTS voice)
    turn_no: int = 0
    model_ms: int = 0  # time waiting for the model, all steps of the turn
    tool_ms: int = 0  # time in tools, all calls of the turn
    notes: list[str] = field(default_factory=list)


# --- conversation rows --------------------------------------------------------------------


def open_conversation(session: Session, clock: Clock, session_id: str) -> Conversation:
    """Start the agent for a live call. Idempotent: an open conversation is returned as is."""
    existing = session.get(Conversation, session_id)
    if existing is not None:
        return existing
    live = campaigns.get_session(session, session_id)  # CALL_SESSION_NOT_FOUND
    if live.status != "ACTIVE":
        raise AppError("CALL_ALREADY_ENDED", "This call has already ended.", http_status=409)
    language.start_call(
        session, clock, session_id, retailers.get_preferred_language(session, live.retailer_id)
    )
    now = clock.now()
    conversation = Conversation(
        session_id=session_id,
        retailer_id=live.retailer_id,
        distributor_id=retailers.get_distributor_id(session, live.retailer_id),
        state="LISTENING",
        refusals="{}",
        created_at=now,
        updated_at=now,
    )
    session.add(conversation)
    session.flush()
    return conversation


def _load_sentiment(conv: Conversation) -> SentimentState:
    return SentimentState(
        level=Level(conv.sentiment_level),
        calm_streak=conv.calm_streak,
        selling_paused=conv.selling_paused,
        apology_given=conv.apology_given,
        refusals_by_sku=json.loads(conv.refusals or "{}"),
        interruptions=conv.interruptions,
    )


def _save_sentiment(conv: Conversation, state: SentimentState) -> None:
    conv.sentiment_level = int(state.level)
    conv.calm_streak = state.calm_streak
    conv.selling_paused = state.selling_paused
    conv.apology_given = state.apology_given
    conv.refusals = json.dumps(state.refusals_by_sku)
    conv.interruptions = state.interruptions


def _cross_sell_cooldown(session: Session, conv: Conversation) -> bool:
    """True if the retailer was upset at a suggestion on their previous call (FR-19)."""
    previous = session.scalar(
        select(Conversation.upset_at_suggestion)
        .where(
            Conversation.retailer_id == conv.retailer_id, Conversation.session_id != conv.session_id
        )
        .order_by(Conversation.created_at.desc())
        .limit(1)
    )
    return bool(previous)


def _phase(draft: DraftView | None) -> str:
    if draft is None:
        return "GREETING"
    return draft.status


def _record_turn(
    session: Session,
    clock: Clock,
    session_id: str,
    turn_no: int,
    speaker: str,
    text: str,
    store: bool,
) -> None:
    session.add(
        ConversationTurn(
            turn_id=new_id(IdPrefix.TURN),
            session_id=session_id,
            turn_no=turn_no,
            speaker=speaker,
            text=text if store else "",
            created_at=clock.now(),
        )
    )


def _record_sentiment(
    session: Session,
    clock: Clock,
    session_id: str,
    turn_no: int,
    change: SentimentChange,
    phase: str,
) -> None:
    session.add(
        SentimentEvent(
            event_id=new_id(IdPrefix.SENTIMENT),
            session_id=session_id,
            turn_no=turn_no,
            previous_level=Level(change.previous).name,
            level=Level(change.current).name,
            source=change.source.value,
            categories=",".join(change.categories),
            phase=phase,
            created_at=clock.now(),
        )
    )


# --- messages -----------------------------------------------------------------------------


def _history(session: Session, session_id: str) -> list[Message]:
    rows = session.scalars(
        select(ConversationTurn)
        .where(ConversationTurn.session_id == session_id)
        .order_by(*turns_newest_first())
        .limit(HISTORY_TURNS)
    ).all()
    messages: list[Message] = []
    for row in reversed(rows):
        if row.speaker == "RETAILER" and row.text:
            messages.append(Message("user", row.text))
        elif row.speaker == "AGENT" and row.interrupted:
            # Only what the retailer heard is kept (ADR-013); the model is told it was cut off.
            heard = f"{row.text} " if row.text else ""
            messages.append(Message("assistant", f"{heard}[interrupted by the retailer]"))
        elif row.speaker == "AGENT" and row.text:
            messages.append(Message("assistant", row.text))
    return messages


# Tools that change state. The model sees only the text of earlier turns, so it is told which
# of these already ran, or it may repeat them (an item added twice, a complaint escalated twice).
_ACTIONS = frozenset(
    {
        "update_order_draft",
        "remove_order_item",
        "record_order_confirmation",
        "submit_order",
        "schedule_callback",
        "escalate_to_human",
        "register_order_complaint",
        "set_do_not_call",
        "record_market_insight",
        "record_recommendation_response",
    }
)
_ACTION_FIELDS = (
    "sku_id",
    "quantity",
    "selling_unit",
    "mode",
    "reason",
    "reason_code",
    "issue_type",
    "order_id",
    "category",
    "after",
)
MAX_EARLIER_ACTIONS = 12


def _earlier_actions(session: Session, conv: Conversation) -> list[str]:
    rows = session.scalars(
        select(ToolCallLog)
        .where(
            ToolCallLog.session_id == conv.session_id,
            ToolCallLog.turn_no < conv.turn_count,
            ToolCallLog.tool_name.in_(_ACTIONS),
        )
        .order_by(ToolCallLog.turn_no, ToolCallLog.created_at)
    ).all()
    done = []
    for row in rows[-MAX_EARLIER_ACTIONS:]:
        try:
            args = json.loads(row.arguments or "{}")
        except ValueError:
            args = {}
        # Only short structured fields: free text (summaries, notes) stays out.
        brief = ", ".join(f"{k}={args[k]}" for k in _ACTION_FIELDS if args.get(k) is not None)
        done.append(f"turn {row.turn_no} {row.tool_name}({brief}) -> {row.result_code}")
    return done


_OPEN_DRAFT = frozenset({"EMPTY", "DRAFT", "AWAITING_CONFIRMATION", "FAILED"})


def end_on_disconnect(
    session: Session,
    clock: Clock,
    session_id: str,
    *,
    outcome_without_order: CallOutcome = CallOutcome.DISCONNECTED,
    summary: str = "The call was disconnected before the agent ended it.",
) -> str | None:
    """The line dropped, or the operator hung up, before the agent ended the call (M12).

    - An order still being built or read back is cancelled (reason DISCONNECTED). Nothing is
      confirmed or submitted because of a disconnect.
    - A confirmed order is not dropped: the retailer said yes to that exact version. If it was
      not submitted, it is marked SUBMISSION_PENDING, retried with its own key and followed up
      by a person.
    - The call records its outcome: ORDER_SUBMITTED if an order was placed, else
      `outcome_without_order` (DISCONNECTED; ESCALATED when the backend closes the call).

    Idempotent: a call that already ended is left as it is. Returns the outcome recorded.
    """
    live = campaigns.get_session(session, session_id)  # CALL_SESSION_NOT_FOUND
    conv = session.scalar(
        select(Conversation).where(Conversation.session_id == session_id).with_for_update()
    )
    if live.status == "ENDED" or (conv is not None and conv.ended):
        return None
    if conv is not None and conv.draft_id is not None:
        draft = orders.get_draft(session, conv.draft_id)
        if draft.status in _OPEN_DRAFT:
            orders.cancel_draft(session, clock, draft.draft_id, reason="DISCONNECTED")
        elif draft.status == "CONFIRMED":
            orders.mark_submission_pending(session, clock, draft.draft_id)
            if not followups.has_escalation(session, session_id, "ORDER_SUBMISSION_PENDING"):
                followups.create_escalation(
                    session,
                    clock,
                    session_id=session_id,
                    reason_code="ORDER_SUBMISSION_PENDING",
                    summary="The retailer confirmed the order, then the call dropped before it "
                    "was placed. It is being retried; please make sure it was placed once.",
                )
    placed = orders.order_ids_for_call(session, session_id)
    outcome = CallOutcome.ORDER_SUBMITTED if placed else outcome_without_order
    campaigns.complete_session(
        session,
        clock,
        session_id,
        outcome=outcome,
        summary=summary,
        order_id=placed[-1] if placed else None,
    )
    if conv is not None:
        conv.ended = True
        conv.updated_at = clock.now()
    session.flush()
    return outcome.value


def record_interruption(
    session: Session, clock: Clock, session_id: str, turn_no: int, heard_text: str
) -> None:
    """The retailer cut the agent's reply short (voice barge-in, ADR-013).

    The agent turn keeps only the text that was played in full, and is flagged, so unheard
    text is never treated as said. An interrupted read-back is not a read-back: the order must
    be read back again before a yes can confirm it (FR-13).
    """
    conv = session.scalar(
        select(Conversation).where(Conversation.session_id == session_id).with_for_update()
    )
    if conv is None:
        raise AppError("CONVERSATION_NOT_OPEN", "Open the conversation first.", http_status=409)
    row = session.scalar(
        select(ConversationTurn).where(
            ConversationTurn.session_id == session_id,
            ConversationTurn.turn_no == turn_no,
            ConversationTurn.speaker == "AGENT",
        )
    )
    if row is not None:
        row.text = heard_text if row.text else ""  # a stored transcript stays off when off
        row.interrupted = True
    conv.read_back_version = None
    conv.updated_at = clock.now()
    session.flush()


def _base_messages(
    session: Session,
    clock: Clock,
    conv: Conversation,
    tracker: SentimentTracker,
    opening: bool,
    spoken: LanguageView,
    language_turn: LanguageTurn | None,
    *,
    follows_model: bool = False,
) -> list[Message]:
    context = retailers.get_retailer_context(session, conv.retailer_id, clock)
    draft = orders.get_draft(session, conv.draft_id) if conv.draft_id else None
    products = (
        catalogue.get_products(session, {line.sku_id for line in draft.lines}) if draft else {}
    )
    suggestion_made = session.scalar(
        select(SuggestionLog.suggestion_id)
        .where(SuggestionLog.session_id == conv.session_id)
        .limit(1)
    )
    profile = context.retailer
    messages = [
        Message("system", POLICY_PROMPT),
        Message(
            "system",
            state_instructions(
                tracker.state, abuse_stopped=conv.abuse_escalated, identity=conv.identity
            ),
        ),
        Message(
            "system", language_instructions(spoken, language_turn, follows_model=follows_model)
        ),
        Message(
            "system",
            context_block(
                name=profile.display_name,
                city=profile.city,
                language=profile.preferred_language,
                outlet=profile.outlet_type,
                segment=profile.segment,
                draft=draft,
                product_names={
                    sku: f"{p.product_name} {p.pack_size}" for sku, p in products.items()
                },
                suggestion_made=suggestion_made is not None,
                earlier_actions=_earlier_actions(session, conv),
                now=clock.now(),
                calling_window=(
                    context.preferences.calling_window_start,
                    context.preferences.calling_window_end,
                ),
            ),
        ),
    ]
    messages += _history(session, conv.session_id)
    if opening:
        messages.append(
            Message(
                "user",
                "[The call has just connected. Greet the retailer and "
                "check you are speaking with the right shop.]",
            )
        )
    return messages


# --- policy effects -----------------------------------------------------------------------


def _apply_effects(
    session: Session,
    clock: Clock,
    conv: Conversation,
    tracker: SentimentTracker,
    counters: dict[str, int],
    notes: list[str],
    *,
    offers_on_table: bool,
) -> None:
    """Enforced consequences of the state, applied after every step (ADR-018, FR-15)."""
    if tracker.state.selling_paused and not conv.selling_paused:
        pause_suggestions(session, clock, conv.session_id)
        if offers_on_table:
            conv.upset_at_suggestion = True  # upset while a suggestion was on the table
        notes.append("selling_paused")
    if (
        conv.abusive_turns >= ABUSIVE_TURNS_BEFORE_CLOSING
        and not conv.abuse_escalated
        and not conv.ended
    ):
        followups.create_escalation(
            session,
            clock,
            session_id=conv.session_id,
            reason_code="ABUSIVE_LANGUAGE",
            summary="Retailer kept using abusive language. The call was closed politely.",
        )
        conv.abuse_escalated = True
        notes.append("abuse_escalated")
    if (
        counters["tool_failures"] >= ESCALATE_AFTER_TOOL_FAILURES
        and not conv.ended
        and (not followups.has_escalation(session, conv.session_id, "TOOL_FAILURE"))
    ):
        followups.create_escalation(
            session,
            clock,
            session_id=conv.session_id,
            reason_code="TOOL_FAILURE",
            summary="Repeated system problems during the call. Handed to a person.",
        )
        notes.append("tool_failure_escalated")
    if (
        counters["clarifications"] >= ESCALATE_AFTER_CLARIFICATIONS
        and not conv.ended
        and (
            not followups.has_escalation(session, conv.session_id, "REPEATED_CLARIFICATION_FAILURE")
        )
    ):
        followups.create_escalation(
            session,
            clock,
            session_id=conv.session_id,
            reason_code="REPEATED_CLARIFICATION_FAILURE",
            summary="The retailer's quantity could not be understood after several tries.",
        )
        notes.append("clarification_escalated")


def _update_counters(result: ToolResult, counters: dict[str, int]) -> None:
    if not result.ok:
        counters["tool_failures"] += 1
    else:
        counters["tool_failures"] = 0
    if (
        result.name == "resolve_quantity_unit"
        and result.ok
        and result.data.get("requires_clarification")
    ):
        counters["clarifications"] += 1
    elif result.ok and result.name == "resolve_quantity_unit":
        counters["clarifications"] = 0


def _close_on_provider_failure(
    session: Session, clock: Clock, conv: Conversation, language_name: str
) -> str:
    """The model failed on consecutive turns: hand the call to a person, close it politely and
    keep any order as the disconnect rules do (M12, NFR-44). Returns the goodbye."""
    followups.create_escalation(
        session,
        clock,
        session_id=conv.session_id,
        reason_code="PROVIDER_FAILURE",
        summary="The assistant could not answer on several turns. The call was closed politely; "
        "please call the retailer back.",
    )
    end_on_disconnect(
        session,
        clock,
        conv.session_id,
        outcome_without_order=CallOutcome.ESCALATED,
        summary="The assistant could not answer; the call was handed to a person.",
    )
    return TECHNICAL_GOODBYES.get(language_name, TECHNICAL_GOODBYES["English"])


# --- the model loop -----------------------------------------------------------------------


def _ask_once(llm: LLM, messages: list[Message], timeout: float) -> LLMStep:
    future = _EXECUTOR.submit(llm.next_step, messages, tool_specs())
    try:
        return future.result(timeout=timeout)
    except FutureTimeout:
        future.cancel()
        raise LLMTimeout("the model did not answer in time") from None


# The reply's language, as the model marks it when the language follows the model.
_LANGUAGE_MARK = re.compile(r"\[\s*lang(?:uage)?\s*[:=]\s*([A-Za-z]+)\s*\]\s*", re.IGNORECASE)


def split_language_mark(text: str) -> tuple[str | None, str]:
    """The language named by the reply's first marker (None if there is none) and the reply
    with every marker removed: a marker is never spoken or stored."""
    found = _LANGUAGE_MARK.search(text)
    language = found.group(1).capitalize() if found else None
    return language, _LANGUAGE_MARK.sub("", text).strip()


def _reply_again_in(
    llm: LLM, messages: list[Message], reply: str, said: str | None, heard: str, timeout: float
) -> str | None:
    """The same reply, said again in `heard`, or None if the model cannot or does not.

    The model marked its reply with `said` but the retailer spoke `heard`. One extra model call,
    made only on that disagreement; it is never retried, and a failure keeps the first reply."""
    asked = list(messages)
    asked.append(Message("assistant", reply))
    asked.append(
        Message(
            "user",
            f"[Call system, not the retailer] The retailer spoke {heard}"
            + (f", but your reply was in {said}." if said else ", but your reply was not marked.")
            + f" Say the same thing again in {heard}, going by the language of their words and"
            f" not the language they talk about. Begin with [lang: {heard}].",
        )
    )
    try:
        step = _ask_model(llm, asked, timeout)
    except LLMError:
        return None
    if isinstance(step, ToolCalls):
        return None
    marked, text = split_language_mark(step.text)
    return step.text if marked == heard and text else None


def _ask_model(llm: LLM, messages: list[Message], timeout: float) -> LLMStep:
    """One model step. A transient provider failure (rate limit, server error) is retried
    once (M12); a timeout is not, because a second wait would leave the retailer in silence."""
    try:
        return _ask_once(llm, messages, timeout)
    except LLMError as exc:
        if not exc.retryable:
            raise
        time.sleep(MODEL_RETRY_BACKOFF_S)
        return _ask_once(llm, messages, timeout)


def run_turn(
    session: Session,
    clock: Clock,
    llm: LLM,
    adapter: DistributorOrderAdapter,
    session_id: str,
    utterance: str | None,
    *,
    timeout_seconds: float = 8.0,
    correlation_id: str | None = None,
    store_transcript: bool = True,
    speech: SpeechLanguage | None = None,
    classify: Classifier | None = None,
    language_follows_model: bool = False,
) -> TurnResult:
    """One turn. `utterance=None` is the opening turn, when the call has just connected.

    `speech` is the speech recogniser's language metadata for the utterance (voice channel);
    `classify` is the LanguageManager's optional model fallback (ADR-015).
    """
    conv = session.scalar(
        select(Conversation).where(Conversation.session_id == session_id).with_for_update()
    )
    if conv is None:
        raise AppError(
            "CONVERSATION_NOT_OPEN", "Open the conversation before the first turn.", http_status=409
        )
    if conv.ended:
        raise AppError("CALL_ALREADY_ENDED", "This call has already ended.", http_status=409)

    turn_no = conv.turn_count + 1
    conv.turn_count = turn_no
    conv.state = "PROCESSING"
    tracker = SentimentTracker(state=_load_sentiment(conv))
    notes: list[str] = []
    counters = {"tool_failures": 0, "clarifications": 0}
    phase_draft = orders.get_draft(session, conv.draft_id) if conv.draft_id else None

    signals: Signals | None = None
    offers_on_table = False
    if utterance is not None:
        signals = detect_signals(utterance)
        _record_turn(session, clock, session_id, turn_no, "RETAILER", utterance, store_transcript)
        # Identity before any personal disclosure (plan A-5). A denial is final for the call.
        if signals.identity_denied:
            conv.identity = "DENIED"
        elif conv.identity == "PENDING" and signals.identity_confirmed:
            conv.identity = "CONFIRMED"
        offered = session.scalars(
            select(SuggestionLog).where(
                SuggestionLog.session_id == session_id, SuggestionLog.status == "OFFERED"
            )
        ).all()
        offers_on_table = bool(offered)
        refused = tuple(row.sku_id for row in offered) if signals.refusal else ()
        if signals.refusal:
            for row in offered:  # a refused suggestion is recorded as declined
                row.status = "DECLINED"
                row.updated_at = clock.now()
        if signals.abuse:
            conv.abusive_turns += 1
        changes = tracker.observe_retailer_turn(signals, refused_skus=refused)
        for change in changes:
            _record_sentiment(session, clock, session_id, turn_no, change, _phase(phase_draft))
        # The language is decided before the model speaks; the model only follows it.
        language_turn = language.observe_turn(
            session,
            clock,
            session_id,
            turn_no,
            utterance,
            speech=speech,
            # The agent model already judges the language of every turn when it follows the
            # model: a second model call to classify the turn would only add cost and delay.
            classify=None if language_follows_model else classify,
            implicit=not language_follows_model,
        )
        spoken = language_turn.language
    else:
        language_turn = None
        spoken = language.get_language(session, session_id)

    ctx = ToolContext(
        session=session,
        clock=clock,
        conversation=conv,
        tracker=tracker,
        adapter=adapter,
        turn_no=turn_no,
        signals=signals,
        utterance=utterance,
        cross_sell_cooldown=_cross_sell_cooldown(session, conv),
        correlation_id=correlation_id,
    )
    _apply_effects(session, clock, conv, tracker, counters, notes, offers_on_table=offers_on_table)

    messages = _base_messages(
        session,
        clock,
        conv,
        tracker,
        utterance is None,
        spoken,
        language_turn,
        follows_model=language_follows_model,
    )
    last_policy = state_instructions(
        tracker.state, abuse_stopped=conv.abuse_escalated, identity=conv.identity
    )
    results: list[ToolResult] = []
    abuse_counted = False  # the model's report of abuse counts once a turn
    reply_text: str | None = None
    model_s = 0.0
    fallback = False
    try:
        for _ in range(MAX_STEPS):
            asked = time.perf_counter()
            step = _ask_model(llm, messages, timeout_seconds)
            model_s += time.perf_counter() - asked
            if not isinstance(step, ToolCalls):
                reply_text = step.text
                break
            messages.append(Message("assistant", "", tool_calls=step.calls))
            for call in step.calls:
                level_before = tracker.state.level
                result = execute(ctx, call.name, call.arguments)
                results.append(result)
                _update_counters(result, counters)
                # The model hears abuse the word list misses; a turn is counted once.
                if (
                    call.name == "report_sentiment"
                    and result.ok
                    and call.arguments.get("level") == "ABUSIVE"
                    and signals is not None
                    and not signals.abuse
                    and not abuse_counted
                ):
                    conv.abusive_turns += 1
                    abuse_counted = True
                if (
                    call.name == "report_sentiment"
                    and result.ok
                    and tracker.state.level > level_before
                ):
                    _record_sentiment(
                        session,
                        clock,
                        session_id,
                        turn_no,
                        SentimentChange(
                            previous=level_before,
                            current=tracker.state.level,
                            source=SignalSource.MODEL,
                            categories=("MODEL_JUDGEMENT",),
                        ),
                        _phase(phase_draft),
                    )
                _apply_effects(
                    session, clock, conv, tracker, counters, notes, offers_on_table=offers_on_table
                )
                payload = {"ok": result.ok, "code": result.code, "data": result.data}
                if not result.ok:  # tells the model whether trying again could help (NFR-15)
                    payload["retryable"] = result.retryable
                # A changed policy travels inside the tool result: not every provider accepts
                # system messages mid-conversation (ADR-019).
                policy = state_instructions(
                    tracker.state,
                    abuse_stopped=conv.abuse_escalated,
                    identity=conv.identity,
                    ended=conv.ended,
                )
                if policy != last_policy:
                    payload["policy_update"] = policy
                    last_policy = policy
                messages.append(
                    Message(
                        "tool",
                        json.dumps(payload, ensure_ascii=False, default=str),
                        tool_call_id=call.id,
                    )
                )
    except (LLMError, AppError):
        reply_text = None
    # What changed the language this turn, for the language log: the retailer's words
    # (language_turn), a request the model reported (tool), or the model's reply mark.
    change = (
        (language_turn.changed_from, language_turn.reason, language_turn.source)
        if language_turn is not None and language_turn.changed_from
        else (None, None, None)
    )
    marked = None
    if ctx.language_switched:  # the retailer asked for a language the word lists missed
        spoken = language.get_language(session, session_id)
        change = (spoken.previous, "EXPLICIT", "MODEL")
    corrected_from: str | None = None  # the language the model marked, replaced (language log)
    disagreed_with: str | None = None  # the heard language the model would not reply in
    if reply_text is not None:
        asked_for = ctx.language_switched or (
            language_turn is not None and language_turn.source == "REQUEST"
        )
        first_marked, _ = split_language_mark(reply_text)
        wanted = (
            language_to_reply_in(
                Heard(
                    language=language_turn.heard,
                    source=language_turn.source,
                    words=len(utterance.split()),
                ),
                marked=first_marked,
                call_language=spoken.current,
                asked_for_language=asked_for,
            )
            if language_follows_model and language_turn is not None and utterance is not None
            else None
        )
        if wanted:
            asked = time.perf_counter()
            again = _reply_again_in(
                llm, messages, reply_text, first_marked, wanted, timeout_seconds
            )
            model_s += time.perf_counter() - asked
            if again is not None:
                corrected_from = first_marked or spoken.current
                reply_text = again
            else:
                disagreed_with = wanted
        marked, reply_text = split_language_mark(reply_text)
        if language_follows_model and marked is not None and utterance is not None:
            followed = language.follow_reply(session, clock, session_id, turn_no, marked)
            spoken = followed.language
            if followed.changed_from:
                change = (followed.changed_from, followed.reason, followed.source)
        if not reply_text:
            reply_text = None
    if reply_text is None:
        fallback = True
        reply_text = FALLBACK_REPLIES.get(spoken.current, FALLBACK_REPLY)
    conv.fallback_streak = conv.fallback_streak + 1 if fallback else 0
    if conv.fallback_streak >= ESCALATE_AFTER_FALLBACKS and not conv.ended:
        reply_text = _close_on_provider_failure(session, clock, conv, spoken.current)
        notes.append("provider_failure_escalated")

    guarded = guardrails.check_reply(reply_text, submitted_this_turn=ctx.submitted_this_turn)
    final_text = guarded.text
    if is_apology(final_text):
        tracker.record_apology()
    _record_turn(session, clock, session_id, turn_no, "AGENT", final_text, store_transcript)
    log_turn(
        TurnLanguage(
            session_id=session_id,
            turn_no=turn_no,
            at=clock.now(),
            heard=language_turn.heard if language_turn else None,
            heard_source=language_turn.source if language_turn else None,
            heard_confidence=language_turn.heard_confidence if language_turn else None,
            model_marked=marked,
            spoken=spoken.current,
            changed_from=change[0],
            change_reason=change[1],
            change_source=change[2],
            unsupported=language_turn.unsupported if language_turn else None,
            corrected_from=corrected_from,
            kept_against=disagreed_with,
        )
    )

    _save_sentiment(conv, tracker.state)
    conv.state = "LISTENING"
    conv.updated_at = clock.now()
    session.flush()
    draft = orders.get_draft(session, conv.draft_id) if conv.draft_id else None
    return TurnResult(
        reply=final_text,
        fallback_used=fallback,
        guard_reason=guarded.reason,
        state=conv.state,
        sentiment_level=Level(tracker.state.level).name,
        selling_paused=tracker.state.selling_paused,
        ended=conv.ended,
        tool_calls=tuple(results),
        submitted_order=(
            OrderRecord.model_validate(ctx.submitted_order) if ctx.submitted_order else None
        ),
        draft=draft,
        language=spoken.current,
        turn_no=turn_no,
        model_ms=int(model_s * 1000),
        tool_ms=sum(r.latency_ms for r in results),
        notes=notes,
    )
