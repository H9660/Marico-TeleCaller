import pytest

from app.agent.guardrails import SAFE_EMPTY, SAFE_NOT_PLACED, check_reply


@pytest.mark.parametrize(
    "text",
    [
        "Aapka order successfully capture ho gaya hai. Dhanyavaad!",
        "Order placed.",
        "Aapka order ho gaya.",
        "Your order is confirmed and submitted.",
    ],
)
def test_success_claims_are_blocked_without_submission(text):
    result = check_reply(text, submitted_this_turn=False)
    assert result.replaced and result.text == SAFE_NOT_PLACED
    assert result.reason == "ORDER_CLAIM_WITHOUT_SUBMISSION"


def test_success_claim_is_allowed_after_submission_this_turn():
    assert not check_reply(
        "Aapka order successfully capture ho gaya hai.", submitted_this_turn=True
    ).replaced


@pytest.mark.parametrize(
    "text",
    [
        "Kya main order place kar doon?",
        "Parachute 500 ml ke 15 pieces, kya sahi hai?",
    ],
)
def test_questions_about_an_order_are_not_claims(text):
    assert not check_reply(text, submitted_this_turn=False).replaced


def test_mentions_of_sentiment_are_never_said():
    result = check_reply("Aapka sentiment abhi angry lag raha hai.", submitted_this_turn=False)
    assert result.replaced and result.text == SAFE_EMPTY


@pytest.mark.parametrize("text", ["", "   "])
def test_empty_reply_is_replaced(text):
    assert check_reply(text, submitted_this_turn=False).text == SAFE_EMPTY
