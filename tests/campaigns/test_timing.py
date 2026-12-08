"""Calling-window arithmetic and callback resolution (plan D-11, M7 acceptance)."""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.campaigns.timing import next_window_start, resolve_callback, window_contains
from app.core.errors import AppError

IST = ZoneInfo("Asia/Kolkata")
DAY = datetime(2026, 11, 20, tzinfo=IST)
EVENING = (time(17), time(19))  # a typical 17:00-19:00 retailer


def ist(hour, minute=0, day=DAY):
    return day.replace(hour=hour, minute=minute)


def test_window_is_start_inclusive_end_exclusive():
    assert window_contains(ist(17), *EVENING)
    assert window_contains(ist(18, 59), *EVENING)
    assert not window_contains(ist(19), *EVENING)
    assert not window_contains(ist(16, 59), *EVENING)


def test_next_window_start_before_today_is_today():
    assert next_window_start(ist(11), *EVENING) == ist(17)


def test_next_window_start_inside_window_is_now():
    assert next_window_start(ist(18), *EVENING) == ist(18)


def test_next_window_start_after_close_is_tomorrow():
    assert next_window_start(ist(20), *EVENING) == ist(17, day=DAY + timedelta(days=1))


def test_after_five_pm_resolves_to_a_concrete_ist_time():
    """Plan M7 acceptance: a callback 'after 5 PM' becomes one concrete time."""
    resolved, note = resolve_callback(ist(11), *EVENING, after=time(17))
    assert resolved == ist(17)
    assert resolved.tzinfo == IST
    assert note is None


def test_after_a_time_already_passed_inside_the_window_is_now():
    resolved, _ = resolve_callback(ist(18, 10), *EVENING, after=time(17))
    assert resolved == ist(18, 10)


def test_after_a_time_that_is_past_a_morning_window_moves_to_tomorrow():
    morning = (time(10), time(12))
    resolved, note = resolve_callback(ist(13), *morning, after=time(9))
    assert resolved == ist(10, day=DAY + timedelta(days=1))
    assert note and "calling window" in note


def test_exact_time_inside_window_is_kept():
    resolved, note = resolve_callback(ist(11), *EVENING, at=ist(18, 30))
    assert resolved == ist(18, 30)
    assert note is None


def test_exact_time_outside_window_is_refused_with_the_window():
    with pytest.raises(AppError) as exc:
        resolve_callback(ist(11), *EVENING, at=ist(11, 30))
    assert exc.value.code == "CALLBACK_OUTSIDE_WINDOW"
    assert exc.value.details == {"calling_window": "17:00-19:00"}


def test_exact_time_in_the_past_is_refused():
    with pytest.raises(AppError) as exc:
        resolve_callback(ist(18), *EVENING, at=ist(17, 30))
    assert exc.value.code == "CALLBACK_IN_PAST"


def test_exact_time_without_time_zone_is_refused():
    with pytest.raises(AppError) as exc:
        resolve_callback(ist(11), *EVENING, at=datetime(2026, 11, 20, 18, 0))
    assert exc.value.code == "INVALID_CALLBACK_REQUEST"


@pytest.mark.parametrize(("after", "at"), [(None, None), (time(17), ist(18))])
def test_exactly_one_of_after_or_at(after, at):
    with pytest.raises(AppError) as exc:
        resolve_callback(ist(11), *EVENING, after=after, at=at)
    assert exc.value.code == "INVALID_CALLBACK_REQUEST"


@pytest.mark.parametrize("hour", range(0, 24))
def test_every_resolved_callback_lands_inside_the_window_and_not_in_the_past(hour):
    """Property: whatever time it is now, an 'after' callback is never in the past and
    always falls inside the calling window (on today or a later day)."""
    now = ist(hour, 7)
    for after in (time(9), time(12), time(17), time(23)):
        resolved, _ = resolve_callback(now, *EVENING, after=after)
        assert resolved >= now
        assert window_contains(resolved, *EVENING)
