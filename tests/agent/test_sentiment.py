"""Sentiment signals and the tracker (ADR-018, FR-19). Pure: no database."""

import pytest

from app.agent.sentiment import (
    Level,
    SentimentTracker,
    detect_signals,
    is_apology,
)


@pytest.mark.parametrize(
    ("utterance", "level"),
    [
        ("Mera time waste mat karo", Level.IRRITATED),
        ("Bola na nahi chahiye! Baar baar mat bolo.", Level.IRRITATED),
        ("Gussa mat dilao, bakwas hai", Level.ANGRY),
        ("tum bewakoof ho", Level.ABUSIVE),
        ("Parachute 500 ml ke das", Level.CALM),
        ("bahut badhiya", Level.CALM),
    ],
)
def test_levels_from_phrases(utterance, level):
    assert detect_signals(utterance).level == level


@pytest.mark.parametrize("utterance", ["nahi chahiye", "abhi nahi", "mujhe nahi chahiye"])
def test_refusal_alone_is_not_anger(utterance):
    signals = detect_signals(utterance)
    assert signals.refusal is True
    assert signals.level == Level.CALM


def test_positive_words_are_not_anger():
    assert detect_signals("bahut badhiya, thanks").level == Level.CALM


def test_plain_yes_is_affirmative_not_annoyed():
    signals = detect_signals("haan, confirm kar dijiye")
    assert signals.affirmative and not signals.annoyed_affirmative


def test_annoyed_yes_is_flagged():
    signals = detect_signals("haan haan, jo karna hai karo")
    assert signals.affirmative and signals.annoyed_affirmative


def test_signals_keep_categories_not_words():
    signals = detect_signals("tum bewakoof ho")
    assert signals.categories == ["abuse"]


def test_apology_detection():
    assert is_apology("Maaf kijiye, galti hui.")
    assert not is_apology("Aapka order taiyaar hai.")


def test_rises_at_once():
    tracker = SentimentTracker()
    tracker.observe_retailer_turn(detect_signals("time waste mat karo"))
    assert tracker.state.level == Level.IRRITATED and tracker.state.selling_paused


def test_falls_only_after_calm_turns_and_selling_stays_paused():
    tracker = SentimentTracker()
    tracker.observe_retailer_turn(detect_signals("time waste mat karo"))
    tracker.observe_retailer_turn(detect_signals("Parachute 500 ml"))
    assert tracker.state.level == Level.IRRITATED  # one calm turn is not enough
    tracker.observe_retailer_turn(detect_signals("haan theek hai"))
    assert tracker.state.level == Level.CALM
    assert tracker.state.selling_paused is True  # sticky for the rest of the call


def test_abusive_never_steps_down():
    tracker = SentimentTracker()
    tracker.observe_retailer_turn(detect_signals("tum bewakoof ho"))
    for _ in range(5):
        tracker.observe_retailer_turn(detect_signals("Parachute 500 ml"))
    assert tracker.state.level == Level.ABUSIVE


def test_model_can_raise_but_never_lower():
    tracker = SentimentTracker()
    tracker.observe_model_report(Level.ANGRY)
    tracker.observe_model_report(Level.CALM)
    assert tracker.state.level == Level.ANGRY


def test_same_suggestion_refused_twice_is_irritation():
    tracker = SentimentTracker()
    tracker.observe_retailer_turn(detect_signals("nahi chahiye"), refused_skus=("P006",))
    assert tracker.state.level == Level.CALM
    tracker.observe_retailer_turn(detect_signals("nahi chahiye"), refused_skus=("P006",))
    assert tracker.state.level == Level.IRRITATED


def test_three_interruptions_are_irritation():
    tracker = SentimentTracker()
    for _ in range(3):
        tracker.observe_retailer_turn(detect_signals("haan"), interrupted=True)
    assert tracker.state.level == Level.IRRITATED


def test_apology_once_then_options():
    tracker = SentimentTracker()
    tracker.observe_retailer_turn(detect_signals("bakwas hai"))
    assert tracker.apology_due() and not tracker.options_due()
    tracker.record_apology()
    assert not tracker.apology_due() and tracker.options_due()


# Utterances exactly as Sarvam returned them in the first live browser call (M11, 2026-12-09).
# The lists were romanised only, so none of these yeses could confirm the order.
@pytest.mark.parametrize(
    "utterance",
    [
        "हाँ।",
        "हाँ ठीक है, कन्फर्म कर दीजिए।",
        "मैं ऑर्डर कन्फर्म करता हूँ, मेरी हाँ है।",
        "हां जी, भेज दीजिए",
        "हाँ ठीक है, confirm कर दीजिए",  # codemix: English words in Latin
    ],
)
def test_a_devanagari_yes_is_a_plain_affirmative(utterance):
    signals = detect_signals(utterance)
    assert signals.affirmative and not signals.annoyed_affirmative
    assert signals.level == Level.CALM


@pytest.mark.parametrize(
    ("utterance", "category"),
    [
        ("नहीं चाहिए", "refusal"),
        ("ज़रूरत नहीं है", "refusal"),  # nukta folded: ज़ matches ज
        ("बार बार मत पूछो", "irritation"),
        ("क्या बकवास है", "anger"),
    ],
)
def test_devanagari_refusal_irritation_and_anger(utterance, category):
    assert category in detect_signals(utterance).categories


def test_devanagari_spelling_variants_fold_together():
    """Chandrabindu and anusvara, nukta or not, danda or not: the same word."""
    for variant in ("हाँ", "हां", "हाँ।", "हां॥"):
        assert detect_signals(variant).affirmative, variant
    assert detect_signals("जरूरत नहीं").refusal and detect_signals("ज़रूरत नहीं").refusal


def test_a_devanagari_identity_answer_and_apology():
    assert detect_signals("हाँ जी, आप मेरे से बात कर रहे हैं।").identity_confirmed
    assert detect_signals("गलत नंबर है").identity_denied
    assert is_apology("माफ़ कीजिए, आपकी बात सुनाई नहीं दी")


# --- live-call findings, 2026-12-09: swearing was missed until the model reported it --------


@pytest.mark.parametrize(
    "utterance",
    [
        "Speak in English, bitch.",  # English swearing (live call: missed for two turns)
        "You are just a fucking time pass machine.",
        "आप एक number के मादरचोद आदमी हैं",  # a Devanagari slur (live call: missed)
        "tu chutiya hai kya",
    ],
)
def test_swearing_in_english_hindi_and_devanagari_is_abusive_at_once(utterance):
    assert detect_signals(utterance).level == Level.ABUSIVE


@pytest.mark.parametrize(
    ("utterance", "level"),
    [
        ("Abe jaldi bata kya hai tere paas?", Level.IRRITATED),  # impatience at the agent
        ("अरे जल्दी बता, मेरे को time नहीं है", Level.IRRITATED),
        ("आप बेकार हो बिल्कुल", Level.ANGRY),
    ],
)
def test_rude_impatience_and_insults_raise_the_level(utterance, level):
    assert detect_signals(utterance).level == level


def test_asking_for_quick_delivery_is_not_irritation():
    """'Fatafat bhej do' (send it quickly) is an ordinary order, not impatience at the agent."""
    assert detect_signals("Parachute ke 10 piece fatafat bhej do").level == Level.CALM
    assert detect_signals("फटाफट भेज दो").level == Level.CALM
