"""M10 mock data: language situations the workbook does not contain.

The workbook has one language per retailer and no transcripts, so switching behaviour is
tested on synthetic turns, synthetic speech metadata and a synthetic fixture.
"""

from itertools import cycle, islice

import pytest

from app.agent.language_classifier import LLMLanguageClassifier
from app.language.manager import SpeechLanguage, initial_state, observe
from app.retailers.models import Retailer, RetailerPreference
from tests.scenarios.runner import check_expectations, check_invariants, play
from tests.scenarios.scenario_fixtures import ScenarioFixture, load_fixtures


def test_a_retailer_who_code_mixes_every_turn_is_never_switched():
    state = initial_state("Hindi")
    turns = [
        "please send it today, aur bhej do",
        "haan ji bhej do please, aur jaldi, thank you",
        "Can you check, kitna stock hai abhi?",
        "same as last time, wahi bhej do",
    ]
    for text in turns * 3:
        state = observe(state, text).state
        assert state.current == "Hindi"


def test_speech_metadata_flipping_every_turn_never_switches():
    """Noisy recognition: hi, en, hi, en ... never two in a row, so never a switch."""
    state = initial_state("Hindi")
    flips = islice(cycle([SpeechLanguage("en-IN", 0.95), SpeechLanguage("hi-IN", 0.95)]), 10)
    for speech in flips:
        state = observe(state, "x", speech=speech).state
    assert state.current == "Hindi"


def test_odia_speech_keeps_an_odia_call_in_odia():
    state = initial_state("Odia")
    for text in ("ମୋତେ ଦଶଟା ପ୍ୟାକେଟ ଦରକାର", "ହଁ, ପଠାଇ ଦିଅନ୍ତୁ"):
        decision = observe(state, text, speech=SpeechLanguage("or-IN", 0.9))
        state = decision.state
        assert state.current == "Odia" and decision.reason is None


def test_a_classifier_whose_model_throws_anything_gives_no_signal():
    class Broken:
        def next_step(self, messages, tools):
            raise RuntimeError("connection reset")

    classifier = LLMLanguageClassifier(Broken())
    assert classifier("please send it today, aur bhej do", ("English", "Hindi")) is None
    decision = observe(
        initial_state("Hindi"), "please send it today, aur bhej do", classify=classifier
    )
    assert decision.state.current == "Hindi"


@pytest.mark.db
def test_a_retailer_with_a_language_outside_the_map_is_offered_hindi_or_english(db_session):
    """A synthetic retailer whose language the system has never heard of (rolled back)."""
    from app.agent.llm import FakeLLM, Reply
    from app.agent.orchestrator import open_conversation, run_turn
    from app.orders.adapters import MockOrderAdapter
    from tests.campaigns.conftest import at
    from tests.campaigns.helpers import live_session

    clock, adapter = at(18), MockOrderAdapter()

    db_session.get(Retailer, "R003").preferred_language = "Punjabi"
    db_session.get(RetailerPreference, "R003").preferred_language = "Punjabi"
    db_session.flush()
    call = live_session(db_session, "R003", clock)
    open_conversation(db_session, clock, call)
    llm = FakeLLM([Reply("Namaste. Hindi ya English?")])
    opening = run_turn(db_session, clock, llm, adapter, call, None)
    assert opening.language == "Hindi" and not opening.fallback_used
    system = "\n".join(m.content for m in llm.calls[0][0] if m.role == "system")
    assert "Punjabi, cannot be spoken" in system


@pytest.mark.db
def test_an_assamese_retailer_chooses_english_then_drifts_back_to_hindi(db_session):
    """CS01 played for R020 (Assamese, workbook). The retailer picks English, then keeps
    speaking Hinglish: after two such turns the call moves to Hindi (ADR-015), the order goes
    through, and every invariant holds."""
    raw = load_fixtures()["CS01"].model_dump()
    raw["retailer"] = "R020"
    raw["turns"].insert(
        1,
        {
            "say": "English please",
            "script": [{"reply": "Sure, we will speak in English."}],
            "expect": {"language": "English"},
        },
    )
    raw["expect"]["final"]["language"] = "Hindi"
    raw["expect"]["final"].pop("identity")  # R020's own name is not in CS01's greeting
    fixture = ScenarioFixture.model_validate(raw)
    played, turn_failures = play(db_session, fixture)
    assert turn_failures == []
    assert [r.language for r in played.results] == ["Hindi", "English", "English", "Hindi"]
    assert [(e.to_language, e.reason) for e in played.language_events] == [
        ("English", "CHOICE"),
        ("Hindi", "IMPLICIT"),
    ]
    assert len(played.orders) == 1
    assert check_invariants(db_session, played) == []
    assert check_expectations(fixture, played) == []


@pytest.mark.db
def test_the_invariant_catches_an_unrecorded_language_change(db_session):
    played, _ = play(db_session, load_fixtures()["CS05"])
    assert check_invariants(db_session, played) == []
    played.language_events = []
    assert any(f.startswith("language: changes") for f in check_invariants(db_session, played))


@pytest.mark.db
def test_the_invariant_catches_a_language_that_cannot_be_spoken(db_session):
    from dataclasses import replace

    played, _ = play(db_session, load_fixtures()["CS01"])
    played.results[-1] = replace(played.results[-1], language="Assamese")
    failures = check_invariants(db_session, played)
    assert any("spoke Assamese" in f for f in failures)
