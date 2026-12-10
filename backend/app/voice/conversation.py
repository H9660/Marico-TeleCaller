"""The gateway's side of the Agent Orchestrator (ADR-001, ADR-010: in-process).

Each call is one committed transaction in a worker thread, like the text API: the orchestrator
and the business modules are synchronous and own the truth; the gateway is asyncio. The
gateway never touches tables; it gets an `AgentReply` and reports what was heard.
"""

import asyncio
from dataclasses import dataclass, fields
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.agent.llm import LLM
from app.agent.orchestrator import (
    TurnResult,
    end_on_disconnect,
    open_conversation,
    record_interruption,
    run_turn,
)
from app.core.clock import Clock
from app.core.ids import IdPrefix, new_id
from app.language import service as language
from app.language.manager import Classifier, SpeechLanguage
from app.orders.adapters import DistributorOrderAdapter
from app.voice.gateway import AgentReply, TurnTiming, segments_of
from app.voice.models import VoiceTurn
from app.voice.speech import Transcript


@dataclass
class AgentConversation:
    session_factory: sessionmaker[Session]
    clock: Clock
    llm: LLM
    adapter: DistributorOrderAdapter
    session_id: str
    timeout_seconds: float = 8.0
    store_transcript: bool = True
    classify: Classifier | None = None
    language_follows_model: bool = False
    transport_name: str = "FAKE"

    def _turn(self, utterance: str | None, speech: SpeechLanguage | None) -> TurnResult:
        with self.session_factory() as session, session.begin():
            if utterance is None:
                open_conversation(session, self.clock, self.session_id)
            return run_turn(
                session,
                self.clock,
                self.llm,
                self.adapter,
                self.session_id,
                utterance,
                timeout_seconds=self.timeout_seconds,
                store_transcript=self.store_transcript,
                speech=speech,
                classify=self.classify,
                language_follows_model=self.language_follows_model,
            )

    @staticmethod
    def _reply(result: TurnResult) -> AgentReply:
        return AgentReply(
            turn_no=result.turn_no,
            language=result.language,
            segments=segments_of(result.reply),
            ended=result.ended,
            model_ms=result.model_ms,
            tool_ms=result.tool_ms,
        )

    def starting_language(self) -> str:
        """The language to open the speech recogniser in (before the greeting)."""
        with self.session_factory() as session, session.begin():
            open_conversation(session, self.clock, self.session_id)
            return language.get_language(session, self.session_id).current

    async def open(self) -> AgentReply:
        return self._reply(await asyncio.to_thread(self._turn, None, None))

    async def respond(self, utterance: str, transcript: Transcript) -> AgentReply:
        speech = (
            SpeechLanguage(transcript.language, transcript.language_confidence)
            if transcript.language and transcript.language_confidence is not None
            else None
        )
        return self._reply(await asyncio.to_thread(self._turn, utterance, speech))

    async def interrupted(self, turn_no: int, heard_text: str) -> None:
        def record() -> None:
            with self.session_factory() as session, session.begin():
                record_interruption(session, self.clock, self.session_id, turn_no, heard_text)

        await asyncio.to_thread(record)

    async def disconnected(self) -> None:
        """The call ended without the agent ending it: outcome and open order settled (M12)."""

        def settle() -> None:
            with self.session_factory() as session, session.begin():
                end_on_disconnect(session, self.clock, self.session_id)

        await asyncio.to_thread(settle)

    async def record_timing(self, timing: TurnTiming) -> None:
        values: dict[str, Any] = {f.name: getattr(timing, f.name) for f in fields(timing)}

        def save() -> None:
            with self.session_factory() as session, session.begin():
                session.add(
                    VoiceTurn(
                        id=new_id(IdPrefix.VOICE_TURN),
                        session_id=self.session_id,
                        transport=self.transport_name,
                        created_at=self.clock.now(),
                        **values,
                    )
                )

        await asyncio.to_thread(save)
