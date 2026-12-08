"""M11: the gateway driving the real orchestrator and database (fake transport and speech).

The acceptance case "cancelled output is not recorded as spoken" (ADR-013), plus its business
consequence: a read-back the retailer talked over is not a read-back (FR-13).
"""

import asyncio

import pytest
from sqlalchemy import select

from app.agent.llm import FakeLLM
from app.agent.models import Conversation, ConversationTurn, ToolCallLog
from app.core.db import make_session_factory
from app.orders.adapters import MockOrderAdapter
from app.orders.models import Order
from app.voice.audio import silence, tone
from app.voice.conversation import AgentConversation
from app.voice.gateway import VoiceSession, split_sentences
from app.voice.models import VoiceTurn
from app.voice.speech import FakeSTT, FakeTTS
from app.voice.transport import FakeTransport
from tests.agent.conftest import reply, tool
from tests.campaigns.conftest import at
from tests.campaigns.helpers import live_session

pytestmark = pytest.mark.db

RATE = 16000
PER_CHAR = 0.012
READ_BACK = (
    "Aapka order hai: Parachute Coconut Oil 500 ml, das piece. "
    "Iska total paanch sau chaalis rupaye hai. Kya main yeh order confirm kar doon?"
)


async def until(condition, timeout=8.0):
    for _ in range(int(timeout / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


def test_talking_over_the_read_back_means_it_was_not_read_back(committed, db_engine):
    with committed() as session, session.begin():
        call = live_session(session, "R002", at(18))
    llm = FakeLLM(
        [
            reply("Namaste ji, kya main Modern Kirana Store se baat kar rahi hoon?"),
            tool("update_order_draft", sku_id="P001", quantity=10, selling_unit="piece"),
            tool("validate_order"),
            reply(READ_BACK),
            tool("record_order_confirmation"),  # the backend must refuse this
            reply("Main order ek baar poora padh deti hoon."),
        ]
    )
    conversation = AgentConversation(
        session_factory=make_session_factory(db_engine),
        clock=at(18),
        llm=llm,
        adapter=MockOrderAdapter(),
        session_id=call,
    )
    transport = FakeTransport()
    stt = FakeSTT(["Haan ji, Parachute 500 ml ke das piece bhej do", "Haan, confirm kar do"])
    session = VoiceSession(
        transport,
        stt,
        FakeTTS(seconds_per_char=PER_CHAR),
        conversation,
        language=conversation.starting_language(),
        on_timing=conversation.record_timing,
    )
    first = split_sentences(READ_BACK)[0]

    async def main():
        runner = asyncio.create_task(session.run())
        await until(lambda: len(session.timings) == 1)
        await transport.say(tone(0.3, RATE) + silence(0.3, RATE))
        await until(lambda: session.state == "SPEAKING")
        start = transport.played_seconds()
        await until(lambda: transport.played_seconds() - start >= len(first) * PER_CHAR + 0.05)
        await transport.say(tone(0.3, RATE) + silence(0.3, RATE))  # "Haan, confirm kar do"
        await until(lambda: len(session.timings) == 3)
        await transport.hang_up()
        await asyncio.wait_for(runner, timeout=10)

    asyncio.run(main())

    with committed() as db:
        agent_turn = db.scalar(
            select(ConversationTurn).where(
                ConversationTurn.session_id == call,
                ConversationTurn.turn_no == 2,
                ConversationTurn.speaker == "AGENT",
            )
        )
        assert agent_turn.interrupted and agent_turn.text == first
        refused = db.scalar(
            select(ToolCallLog.result_code).where(
                ToolCallLog.session_id == call,
                ToolCallLog.tool_name == "record_order_confirmation",
            )
        )
        assert refused == "NOT_READ_BACK"
        assert db.get(Conversation, call).read_back_version is None
        assert db.scalars(select(Order)).all() == []
        timings = db.scalars(
            select(VoiceTurn).where(VoiceTurn.session_id == call).order_by(VoiceTurn.created_at)
        ).all()
        assert [(t.turn_no, t.interrupted) for t in timings] == [(1, False), (2, True), (3, False)]
        assert timings[1].sentences_heard == 1 and timings[1].barge_in_stop_ms is not None
        assert all(t.first_audio_out_ms is not None for t in timings)

    # The model was told what the retailer actually heard, never the unheard sentences.
    messages, _ = llm.calls[-1]
    said = [m.content for m in messages if m.role == "assistant" and m.content]
    assert f"{first} [interrupted by the retailer]" in said
    assert not any("confirm kar doon" in text for text in said)
