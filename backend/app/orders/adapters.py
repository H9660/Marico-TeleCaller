"""Distributor order-system adapter (ADR-016).

The distributor's real schema and transport are unknown (plan D-3), so no external payload
is invented here. The prototype uses MockOrderAdapter, which accepts orders and keeps what
it received. Tests use its hooks to inject timeouts, lost replies and rejections.

What the backend requires of a real order system (ADR-005, M12), to be confirmed in its
contract note: an order sent again with the same idempotency key is not placed twice; the
first answer is returned again. That is what makes a retry after a timeout safe, when the
order system may or may not have received the order.
"""

from typing import Protocol

from pydantic import BaseModel

from app.orders.schemas import OrderRecord


class OMSUnavailable(Exception):
    """Timeout or connection failure. The order was not accepted; retry with the same key."""


class OMSAck(BaseModel):
    accepted: bool
    ack_id: str | None = None
    reason: str | None = None


class DistributorOrderAdapter(Protocol):
    def submit(self, record: OrderRecord, idempotency_key: str) -> OMSAck: ...


class MockOrderAdapter:
    def __init__(self) -> None:
        self.received: list[tuple[str, OrderRecord]] = []
        self.fail_next: list[Exception] = []  # raised on the next calls, in order
        self.lose_ack_next = 0  # the next N answers are lost: a timeout after the fact
        self.reject_reason: str | None = None  # when set, the OMS refuses every order
        self._answers: dict[str, OMSAck] = {}  # idempotency key -> the first answer

    def submit(self, record: OrderRecord, idempotency_key: str) -> OMSAck:
        if self.fail_next:
            raise self.fail_next.pop(0)
        ack = self._answers.get(idempotency_key)  # a retry: never placed twice
        if ack is None:
            self.received.append((idempotency_key, record))
            if self.reject_reason is not None:
                ack = OMSAck(accepted=False, reason=self.reject_reason)
            else:
                ack = OMSAck(accepted=True, ack_id=f"MOCK-{record.order_id}")
            self._answers[idempotency_key] = ack
        if self.lose_ack_next:  # the answer, first or repeated, never reaches the backend
            self.lose_ack_next -= 1
            raise OMSUnavailable("accepted, but the answer was lost")
        return ack
