"""Calling-window arithmetic in the business time zone (plan A-1, D-6, D-11).

Every function takes the current time as an aware datetime and uses its time zone (IST in
production). Pure: no database, no wall clock.
"""

from datetime import date, datetime, time, timedelta

from app.core.errors import AppError


def window_contains(moment: datetime, start: time, end: time) -> bool:
    """True if the moment's local time falls in [start, end)."""
    return start <= moment.time() < end


def next_window_start(now: datetime, start: time, end: time) -> datetime:
    """The next moment the calling window is open, at or after `now`."""
    tz = now.tzinfo
    today_open = datetime.combine(now.date(), start, tzinfo=tz)
    if now < today_open:
        return today_open
    if window_contains(now, start, end):
        return now
    return datetime.combine(now.date() + timedelta(days=1), start, tzinfo=tz)


def window_label(start: time, end: time) -> str:
    return f"{start:%H:%M}-{end:%H:%M}"


def resolve_callback(
    now: datetime,
    start: time,
    end: time,
    *,
    after: time | None = None,
    at: datetime | None = None,
) -> tuple[datetime, str | None]:
    """Turn a callback request into one concrete time inside the retailer's calling window.

    - `after`: "call me after 5 PM". The earliest time inside the window, today if it is
      still possible, otherwise the next window opening.
    - `at`: an exact time. It must be in the future and inside the window, else an error
      (the agent then asks for another time).

    Returns (resolved time, note explaining any adjustment).
    """
    if (after is None) == (at is None):
        raise AppError(
            "INVALID_CALLBACK_REQUEST",
            "Give either a time to call back after, or an exact time.",
        )
    if at is not None:
        if at.tzinfo is None:
            raise AppError("INVALID_CALLBACK_REQUEST", "The callback time needs a time zone.")
        at = at.astimezone(now.tzinfo)
        if at <= now:
            raise AppError("CALLBACK_IN_PAST", "The callback time has already passed.")
        if not window_contains(at, start, end):
            raise AppError(
                "CALLBACK_OUTSIDE_WINDOW",
                "The retailer can only be called inside their calling window.",
                http_status=422,
                details={"calling_window": window_label(start, end)},
            )
        return at, None

    earliest = max(after, start)
    day: date = now.date()
    if earliest >= end:  # the window has already closed for the requested time
        day += timedelta(days=1)
        earliest = start
    candidate = datetime.combine(day, earliest, tzinfo=now.tzinfo)
    if candidate < now:
        candidate = now if window_contains(now, start, end) else next_window_start(now, start, end)
    note = None
    if (
        earliest != after
        or day != now.date()
        or candidate != datetime.combine(day, earliest, tzinfo=now.tzinfo)
    ):
        note = f"Moved to the retailer's calling window ({window_label(start, end)})."
    return candidate, note
