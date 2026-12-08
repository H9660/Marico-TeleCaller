"""Injectable clock.

Runtime uses the real current time (plan D-4). Tests pin a FixedClock so recency-based
logic (days since last order, calling windows) stays deterministic (plan A-10).
"""

from datetime import date, datetime
from typing import Protocol
from zoneinfo import ZoneInfo


class Clock(Protocol):
    def now(self) -> datetime:
        """Current time as a timezone-aware datetime in the business time zone."""
        ...

    def today(self) -> date:
        """Current calendar date in the business time zone."""
        ...


class SystemClock:
    def __init__(self, timezone: str) -> None:
        self._tz = ZoneInfo(timezone)

    def now(self) -> datetime:
        return datetime.now(self._tz)

    def today(self) -> date:
        return self.now().date()


class FixedClock:
    """A clock pinned to one instant. Naive datetimes are interpreted in `timezone`."""

    def __init__(self, at: datetime, timezone: str = "Asia/Kolkata") -> None:
        tz = ZoneInfo(timezone)
        self._at = at.replace(tzinfo=tz) if at.tzinfo is None else at.astimezone(tz)

    def now(self) -> datetime:
        return self._at

    def today(self) -> date:
        return self._at.date()
