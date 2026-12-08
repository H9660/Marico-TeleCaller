"""Live smoke tests against the configured brain (opt-in: pytest -m live).

They run only when BRAIN is set in the environment or .env, and they make real API calls.
They confirm what the docs left unconfirmed (docs/integrations/), above all that the tool
result round trip works on the provider in use.
"""

import pytest

from app.agent.llm import Message, Reply, ToolCalls
from app.agent.providers.factory import build_llm
from app.agent.tools import tool_specs
from app.core.config import Settings

pytestmark = pytest.mark.live

SETTINGS = Settings()
if SETTINGS.brain == "none":
    pytest.skip("no brain configured (set BRAIN in .env)", allow_module_level=True)


def test_tool_call_round_trip_on_the_configured_brain():
    llm = build_llm(SETTINGS)
    tools = [s for s in tool_specs() if s.name == "find_products"]
    messages = [
        Message(
            "system",
            "You help a shopkeeper. Always use find_products to look up "
            "products before answering. Answer in one short sentence.",
        ),
        Message("user", "Do you have Parachute coconut oil 500 ml?"),
    ]
    first = llm.next_step(messages, tools)
    assert isinstance(first, ToolCalls), f"expected a tool call, got {first!r}"
    call = first.calls[0]
    assert call.name == "find_products" and isinstance(call.arguments.get("text"), str)

    messages += [
        Message("assistant", "", tool_calls=first.calls),
        Message(
            "tool",
            '{"ok": true, "code": "OK", "data": {"candidates": '
            '[{"sku_id": "P001", "product_name": "Parachute Coconut Oil", '
            '"pack_size": "500 ml"}], "ambiguous": false}}',
            tool_call_id=call.id,
        ),
    ]
    second = llm.next_step(messages, tools)
    assert isinstance(second, Reply) and second.text.strip(), f"no reply after the tool: {second!r}"
