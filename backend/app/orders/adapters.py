"""Distributor order-system adapter (ADR-016).

The distributor's real schema and transport are unknown (plan D-3), so no external payload
is invented here. The prototype uses MockOrderAdapter, which accepts orders and keeps what
it received. Tests use its hooks to inject timeouts and rejections.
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
        self.reject_reason: str | None = None  # when set, the OMS refuses every order

    def submit(self, record: OrderRecord, idempotency_key: str) -> OMSAck:
        if self.fail_next:
            raise self.fail_next.pop(0)
        self.received.append((idempotency_key, record))
        if self.reject_reason is not None:
            return OMSAck(accepted=False, reason=self.reject_reason)
        return OMSAck(accepted=True, ack_id=f"MOCK-{record.order_id}")
