"""The per-turn context block (pure): what the backend tells the model it must not have to
remember."""

from app.agent.policy import context_block
from app.orders.schemas import DraftLine, DraftView

PROFILE = dict(name="Shop", city="Pune", language="Marathi", outlet="Kirana", segment="Low")


def _draft(*lines: tuple[str, int]) -> DraftView:
    return DraftView(
        draft_id="D",
        retailer_id="R001",
        distributor_id="D001",
        status="DRAFT",
        version=2,
        lines=[
            DraftLine(sku_id=s, quantity=q, selling_unit="piece", unit_resolution="EXPLICIT")
            for s, q in lines
        ],
    )


def test_order_lines_carry_product_names_when_known():
    text = context_block(
        **PROFILE,
        draft=_draft(("P001", 10), ("P999", 2)),
        product_names={"P001": "Parachute Coconut Oil 500 ml"},
    )
    assert "P001 Parachute Coconut Oil 500 ml x 10 piece" in text
    assert "P999 x 2 piece" in text  # an unknown SKU keeps its ID alone


def test_an_empty_order_and_the_suggestion_flag():
    assert "Current order: empty." in context_block(**PROFILE, draft=None)
    assert "No product suggestion" in context_block(**PROFILE, draft=None)
    made = context_block(**PROFILE, draft=None, suggestion_made=True)
    assert "do not call get_recommendations again" in made


def test_the_policy_says_replies_are_spoken():
    """Replies go to text-to-speech: lists and symbols would be read out (M11 voice)."""
    from app.agent.policy import POLICY_PROMPT

    assert "spoken aloud" in POLICY_PROMPT and "no lists" in POLICY_PROMPT
    # Sarvam TTS: romanised Hindi "significantly reduces" quality (docs/integrations/sarvam.md)
    assert "own script" in POLICY_PROMPT and "Devanagari" in POLICY_PROMPT


def test_an_ended_call_is_told_only_to_say_goodbye_never_a_reason():
    """Live call, 2026-12-09: after end_call the model was given the abuse instruction and read
    it out on a calm call. An ended call now gets only a goodbye instruction."""
    from app.agent.policy import state_instructions
    from app.agent.sentiment import SentimentState

    text = state_instructions(SentimentState(), abuse_stopped=False, ended=True)
    assert "goodbye" in text and "abusive" not in text.lower()
    abusive = state_instructions(SentimentState(), abuse_stopped=True, ended=False)
    assert "abusive" in abusive.lower()


def test_the_context_gives_the_current_time_and_calling_window():
    """Rehearsal f (2026-12-10): without today's date the model invented a past one for a
    callback. The backend now tells it the time and the window."""
    from datetime import datetime, time
    from zoneinfo import ZoneInfo

    now = datetime(2026, 11, 20, 18, 5, tzinfo=ZoneInfo("Asia/Kolkata"))
    text = context_block(**PROFILE, draft=None, now=now, calling_window=(time(17), time(19)))
    assert "Now: Friday 20 November 2026, 18:05 IST." in text
    assert "Calling window: 17:00 to 19:00 IST." in text


def test_the_policy_says_how_to_give_a_callback_time():
    from app.agent.policy import POLICY_PROMPT

    assert "pass after as 24-hour HH:MM" in POLICY_PROMPT


def test_the_language_mark_is_read_and_removed():
    from app.agent.orchestrator import split_language_mark

    assert split_language_mark("[lang: English] Sure, ten pieces.") == (
        "English",
        "Sure, ten pieces.",
    )
    assert split_language_mark("[LANG=hindi]Ji, dus piece.") == ("Hindi", "Ji, dus piece.")
    assert split_language_mark("Ji, dus piece.") == (None, "Ji, dus piece.")
    assert split_language_mark("[lang: Tamil] Sari. [lang: Tamil]") == ("Tamil", "Sari.")


def test_language_instructions_when_the_language_follows_the_model():
    from app.agent.policy import language_instructions
    from app.language.schemas import LanguageView

    view = LanguageView(
        preferred="Hindi",
        current="Hindi",
        previous=None,
        detected=None,
        confidence=0.0,
        awaiting_choice=False,
    )
    text = language_instructions(view, None, follows_model=True)
    assert "language of the retailer's last message" in text
    assert "[lang: <language>]" in text and "The call is in Hindi now" in text
    assert "Speak Hindi in this reply." in language_instructions(view, None)


def test_the_agent_speaks_of_herself_in_the_feminine():
    """The voice is female, so "bol raha hoon" sounded wrong (owner, 2026-12-13)."""
    from app.agent.guardrails import SAFE_EMPTY, SAFE_NOT_PLACED
    from app.agent.policy import POLICY_PROMPT

    assert "use\nthe feminine form" in POLICY_PROMPT and "bol rahi hoon" in POLICY_PROMPT
    spoken = f"{SAFE_NOT_PLACED} {SAFE_EMPTY}"
    assert "sunati hoon" in spoken and "bhejungi" in spoken and "de paayi" in spoken
    for masculine in ("sunata", "bhejunga", "paaya"):
        assert masculine not in spoken
