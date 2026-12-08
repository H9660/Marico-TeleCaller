import pytest

from app.agent.llm import FakeLLM, Message, Reply, ToolCall, ToolCalls
from app.core.clock import FixedClock
from app.orders.adapters import MockOrderAdapter
from tests.campaigns.conftest import at
from tests.campaigns.helpers import live_session


@pytest.fixture
def clock() -> FixedClock:
    return at(18)  # inside the 17:00-19:00 window of R002, R003 and most evening retailers


@pytest.fixture
def adapter() -> MockOrderAdapter:
    return MockOrderAdapter()


@pytest.fixture
def call(db_session, clock):
    """A live call for R002 (distributor D001, not DND). Returns its session ID."""
    return live_session(db_session, "R002", clock)


def tool(name: str, **arguments) -> ToolCalls:
    return ToolCalls((ToolCall(id=f"call_{name}", name=name, arguments=arguments),))


def reply(text: str) -> Reply:
    return Reply(text)


__all__ = ["FakeLLM", "Message", "tool", "reply"]
