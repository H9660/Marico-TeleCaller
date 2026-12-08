"""Telephony boundary for placing a call (plan M13; ADR-014).

The Exotel contract is unknown until spike S3, so no real provider is invented here.
The prototype uses FakeDialer, which simulates call outcomes and records every dial, so
tests can prove "no double dial".
"""

import threading
from typing import Literal, Protocol

from pydantic import BaseModel


class DialerError(Exception):
    """The call could not be placed (connection failure). Nothing reached the retailer."""


class DialResult(BaseModel):
    outcome: Literal["ANSWERED", "UNANSWERED"]
    provider_call_id: str | None = None


class Dialer(Protocol):
    def place_call(self, attempt_id: str, retailer_id: str) -> DialResult: ...


class FakeDialer:
    """Simulated provider.

    `script` maps a retailer ID to outcomes, used in order (default ANSWERED).
    """

    def __init__(self, script: dict[str, list[str]] | None = None) -> None:
        self._script = {k: list(v) for k, v in (script or {}).items()}
        self.calls: list[tuple[str, str]] = []  # (attempt_id, retailer_id), in dial order
        self.fail_next: list[Exception] = []
        self._lock = threading.Lock()

    def place_call(self, attempt_id: str, retailer_id: str) -> DialResult:
        with self._lock:
            self.calls.append((attempt_id, retailer_id))
            if self.fail_next:
                raise self.fail_next.pop(0)
            queue = self._script.get(retailer_id)
            outcome = queue.pop(0) if queue else "ANSWERED"
        if outcome == "CONNECT_FAILED":
            raise DialerError("simulated connection failure")
        return DialResult(outcome=outcome, provider_call_id=f"FAKE-{attempt_id}")

    def dials_for(self, retailer_id: str) -> int:
        with self._lock:
            return sum(1 for _, r in self.calls if r == retailer_id)
