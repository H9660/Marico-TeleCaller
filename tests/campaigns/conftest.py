"""Shared campaign fixtures.

`committed` gives session factories over *committed* data, because the worker runs in its
own transactions. Afterwards it deletes every campaign row and reloads the workbook, which
restores do-not-call flags and stock for every other test.
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.clock import FixedClock

IST = ZoneInfo("Asia/Kolkata")
DAY = datetime(2026, 11, 20, tzinfo=IST)


def at(hour: int, minute: int = 0, day: datetime = DAY) -> FixedClock:
    return FixedClock(day.replace(hour=hour, minute=minute))
