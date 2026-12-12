"""Only a pack size the retailer actually said is accepted (ADR-007 amendment, 2026-12-12)."""

import pytest

from app.units.stated import retailer_said_pack_content


@pytest.mark.parametrize(
    ("utterance", "per_pack"),
    [
        ("24 ka hota hai", 24),
        ("एक box में 12 होते हैं", 12),
        ("हर box में 24 pieces होते हैं", 24),
        ("ek darjan per box", 12),
        ("10 box, 24 per box", 24),
        ("ek box mein bees piece", 20),
    ],
)
def test_a_number_the_retailer_said_for_the_box_is_accepted(utterance, per_pack):
    assert retailer_said_pack_content(utterance, per_pack)


@pytest.mark.parametrize(
    ("utterance", "per_pack"),
    [
        ("Coconut oil 200 ml के 10 box भेज दो।", 1),  # the live call: 1 was never said
        ("10 box bhej do", 10),  # the box count is not the box's content
        ("Parachute 200 ml ke 10 box", 200),  # a pack size is not the box's content
        ("box mein kitne hote hain", 24),
        ("", 12),
        (None, 12),
    ],
)
def test_a_number_the_retailer_did_not_say_for_the_box_is_refused(utterance, per_pack):
    assert not retailer_said_pack_content(utterance, per_pack)
