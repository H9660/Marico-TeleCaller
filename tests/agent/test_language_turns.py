"""M10: the language decided by the backend reaches the model, and the order survives a switch.

The model is FakeLLM, so what is tested is what the backend tells it and what it keeps.
"""

import pytest
from fastapi.testclient import TestClient

from app.agent.language_classifier import LLMLanguageClassifier
from app.agent.llm import FakeLLM, LLMError, Reply, ToolCalls
from app.agent.orchestrator import FALLBACK_REPLIES, open_conversation, run_turn
from app.language import service as language
from app.language.codes import SPOKEN
from app.language.detect import Detection
from app.main import create_app
from tests.agent.conftest import reply, tool
from tests.campaigns.conftest import at
from tests.campaigns.helpers import live_session

ORDER_LINE = dict(sku_id="P001", quantity=12, selling_unit="piece")


def _system_text(llm: FakeLLM) -> str:
    messages, _ = llm.calls[-1]
    return "\n".join(m.content for m in messages if m.role == "system")


def _turn(db_session, clock, adapter, call, llm, utterance, **kwargs):
    return run_turn(db_session, clock, llm, adapter, call, utterance, **kwargs)


def _open(
    db_session, clock, adapter, call, text="Namaste. Kya main sahi dukaan se baat kar rahi hoon?"
):
    open_conversation(db_session, clock, call)
    llm = FakeLLM([reply(text)])
    return _turn(db_session, clock, adapter, call, llm, None), llm


@pytest.mark.db
def test_the_model_is_told_the_preferred_language_at_the_start(db_session, clock, adapter, call):
    result, llm = _open(db_session, clock, adapter, call)
    assert result.language == "Hindi"
    assert "Speak Hindi in this reply." in _system_text(llm)


@pytest.mark.db
def test_an_explicit_switch_reaches_the_model_and_keeps_the_order(db_session, clock, adapter, call):
    """CS05: the order captured in Hindi is the same order after the switch to English."""
    _open(db_session, clock, adapter, call)
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji, boliye.")]), "Haan ji, boliye")
    built = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("update_order_draft", **ORDER_LINE), reply("Ji, 12 piece.")]),
        "Parachute 500 ml ke 12 piece bhej do",
    )
    assert built.language == "Hindi"
    llm = FakeLLM([reply("Sure. Your order is Parachute 500 ml, 12 pieces.")])
    switched = _turn(db_session, clock, adapter, call, llm, "Let us talk in English please")
    assert switched.language == "English"
    system = _system_text(llm)
    assert "Speak English in this reply." in system
    assert "moved from Hindi to English" in system
    # the order so far is still in front of the model, by ID and name
    assert "P001 Parachute Coconut Oil 500 ml x 12 piece" in system
    assert [(line.sku_id, line.quantity) for line in switched.draft.lines] == [("P001", 12)]
    later = FakeLLM([reply("Okay.")])
    after = _turn(db_session, clock, adapter, call, later, "ok")
    assert after.language == "English" and "moved from" not in _system_text(later)


@pytest.mark.db
def test_the_conversation_history_is_kept_across_a_switch(db_session, clock, adapter, call):
    _open(db_session, clock, adapter, call)
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji.")]), "Parachute chahiye")
    llm = FakeLLM([reply("Sure.")])
    _turn(db_session, clock, adapter, call, llm, "English mein baat karo")
    messages, _ = llm.calls[-1]
    spoken = [m.content for m in messages if m.role in ("user", "assistant")]
    assert "Parachute chahiye" in spoken and "English mein baat karo" in spoken


@pytest.mark.db
def test_the_fallback_is_in_the_calls_language(db_session, clock, adapter):
    """R011 prefers Tamil: when the model fails, the retailer hears Tamil, not Hindi."""
    call = live_session(db_session, "R011", clock)
    open_conversation(db_session, clock, call)
    result = _turn(db_session, clock, adapter, call, FakeLLM(error=LLMError("down")), None)
    assert result.fallback_used and result.language == "Tamil"
    assert result.reply == FALLBACK_REPLIES["Tamil"]


def test_every_spoken_language_has_a_fallback():
    assert set(FALLBACK_REPLIES) == SPOKEN


@pytest.mark.db
def test_an_assamese_retailer_is_asked_hindi_or_english_and_the_answer_kept(
    db_session, clock, adapter
):
    """D-8 with workbook retailer R020 (Assamese)."""
    call = live_session(db_session, "R020", clock)
    opening, llm = _open(db_session, clock, adapter, call, "Namaskar. Hindi ya English?")
    assert opening.language == "Hindi"
    assert "Assamese, cannot be spoken" in _system_text(llm)
    llm = FakeLLM([reply("Sure, we will talk in English.")])
    answered = _turn(db_session, clock, adapter, call, llm, "English please")
    assert answered.language == "English"
    assert "cannot be spoken" not in _system_text(llm)
    events = language.list_events(db_session, call)
    assert [(e.to_language, e.reason) for e in events] == [("English", "CHOICE")]


@pytest.mark.db
def test_a_request_for_a_language_that_cannot_be_spoken_is_explained(
    db_session, clock, adapter, call
):
    _open(db_session, clock, adapter, call)
    llm = FakeLLM([reply("Maaf kijiye, Assamese nahi bol sakti. Hindi ya English?")])
    result = _turn(db_session, clock, adapter, call, llm, "Assamese mein bolo")
    assert result.language == "Hindi"
    assert "asked for Assamese, which you cannot speak" in _system_text(llm)


@pytest.mark.db
def test_the_classifier_is_asked_only_for_a_turn_that_could_change_the_language(
    db_session, clock, adapter, call
):
    asked: list[tuple[str, ...]] = []

    def classify(text, candidates):
        asked.append(candidates)
        return Detection("English", 0.95, candidates)

    _open(db_session, clock, adapter, call)
    clear = "Haan ji, das piece bhej do"
    _turn(db_session, clock, adapter, call, FakeLLM([reply("Ji.")]), clear, classify=classify)
    assert asked == []
    english_led = "please send it today, aur bhej do"
    for _ in range(2):
        result = _turn(
            db_session,
            clock,
            adapter,
            call,
            FakeLLM([reply("Ok.")]),
            english_led,
            classify=classify,
        )
    assert len(asked) == 2 and result.language == "English"


# --- the model fallback classifier --------------------------------------------------------


def test_the_classifier_reads_the_models_json():
    llm = FakeLLM([Reply('{"language": "English", "confidence": 0.9}')])
    found = LLMLanguageClassifier(llm)("please send it, aur bhej do", ("English", "Hindi"))
    assert found == Detection("English", 0.9, ("English", "Hindi"))
    messages, tools = llm.calls[0]
    assert tools == [] and "Candidates: English, Hindi" in messages[-1].content


@pytest.mark.parametrize(
    "answer",
    [
        Reply('{"language": "MIXED", "confidence": 0.9}'),
        Reply('{"language": "Tamil", "confidence": 0.9}'),  # not a candidate
        Reply("English, I think"),
        Reply('["English"]'),
        Reply('{"language": "English", "confidence": "high"}'),
        ToolCalls(()),
    ],
)
def test_an_unusable_classifier_answer_is_none(answer):
    assert LLMLanguageClassifier(FakeLLM([answer]))("x", ("English", "Hindi")) is None


def test_a_failing_or_slow_model_gives_no_answer():
    assert LLMLanguageClassifier(FakeLLM(error=LLMError("down")))("x", ("Hindi",)) is None
    slow = FakeLLM([Reply('{"language": "Hindi", "confidence": 1}')], delay=0.5)
    assert LLMLanguageClassifier(slow, timeout_seconds=0.05)("x", ("Hindi",)) is None


# --- HTTP ---------------------------------------------------------------------------------


@pytest.mark.db
def test_the_turn_response_and_state_carry_the_language(test_settings, db_engine, committed):
    with committed() as session, session.begin():
        call = live_session(session, "R002", at(18))
    llm = FakeLLM([Reply("Namaste."), Reply("Sure, in English.")])
    app = create_app(test_settings, clock=at(18), engine=db_engine, llm=llm)
    assert app.state.language_classifier is None  # BRAIN=none: no model to ask
    with TestClient(app) as client:
        opened = client.post(f"/api/v1/conversations/{call}/open").json()
        assert opened["language"] == "Hindi"
        body = client.post(
            f"/api/v1/conversations/{call}/turns", json={"utterance": "English please"}
        ).json()
        assert body["language"] == "English"
        state = client.get(f"/api/v1/conversations/{call}/state").json()
        assert state["language"]["current"] == "English"
        assert state["language"]["previous"] == "Hindi"


def test_a_configured_brain_gets_a_classifier_of_its_own(test_settings):
    """The scripted test model is never the classifier; a real brain gets its own client."""
    settings = test_settings.model_copy(
        update={"brain": "slm", "slm_base_url": "http://localhost:1", "slm_model": "m"}
    )
    llm = FakeLLM([])
    app = create_app(settings, llm=llm)
    classifier = app.state.language_classifier
    assert isinstance(classifier, LLMLanguageClassifier) and classifier._llm is not llm


# --- the model reports a request the word lists missed (ADR-015 amendment, 2026-12-09) -----


@pytest.mark.db
def test_the_model_switches_the_language_when_the_retailer_asks_in_other_words(
    db_session, clock, adapter, call
):
    _open(db_session, clock, adapter, call)
    asked = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("switch_language", language="English"), reply("Sure, let us talk.")]),
        "mujhe yeh bhasha samajh nahi aati yaar",  # no language named: the word lists miss it
    )
    assert asked.tool_calls[0].ok and asked.tool_calls[0].data["language"] == "English"
    assert asked.language == "English"  # this reply and the voice already use it
    assert language.get_language(db_session, call).current == "English"
    events = language.list_events(db_session, call)
    assert [(e.from_language, e.to_language, e.reason, e.source) for e in events] == [
        ("Hindi", "English", "EXPLICIT", "MODEL")
    ]


@pytest.mark.db
def test_the_model_cannot_switch_to_a_language_that_cannot_be_spoken(
    db_session, clock, adapter, call
):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([tool("switch_language", language="Assamese"), reply("Hindi ya English?")]),
        "Axomiya kobo pare?",
    )
    assert result.tool_calls[0].code == "LANGUAGE_NOT_SPOKEN"
    assert result.language == "Hindi" and language.list_events(db_session, call) == []


@pytest.mark.db
def test_the_model_cannot_switch_the_language_unasked_on_the_greeting(
    db_session, clock, adapter, call
):
    open_conversation(db_session, clock, call)
    llm = FakeLLM([tool("switch_language", language="English"), reply("Hello.")])
    result = _turn(db_session, clock, adapter, call, llm, None)
    assert result.tool_calls[0].code == "NO_REQUEST" and result.language == "Hindi"


# --- the language follows the agent model (ADR-015 amendment, 2026-12-10) ------------------


@pytest.mark.db
def test_the_reply_follows_the_retailers_language_in_the_same_turn(
    db_session, clock, adapter, call
):
    """Owner, 2026-12-10: the agent took a turn to follow a change of language. With
    LANGUAGE_FOLLOWS_MODEL the model's marked reply moves the call at once."""
    from sqlalchemy import select

    from app.agent.models import ConversationTurn

    follow = dict(language_follows_model=True)
    _open(db_session, clock, adapter, call)
    llm = FakeLLM([reply("[lang: English] Sure. Parachute 500 ml is 105 rupees a piece.")])
    english = _turn(
        db_session, clock, adapter, call, llm, "Can you tell me the price of Parachute?", **follow
    )
    assert english.language == "English"  # this very reply is spoken in English
    assert english.reply == "Sure. Parachute 500 ml is 105 rupees a piece."
    system = _system_text(llm)
    assert "language of the retailer's last message" in system
    assert "Speak Hindi in this reply." not in system
    events = language.list_events(db_session, call)
    assert [(e.from_language, e.to_language, e.reason, e.source) for e in events][-1] == (
        "Hindi",
        "English",
        "FOLLOWED",
        "MODEL",
    )
    hindi = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([reply("[lang: Hindi] Ji, kitne piece bhejun?")]),
        "Achha theek hai, bhej do",
        **follow,
    )
    assert hindi.language == "Hindi" and hindi.reply == "Ji, kitne piece bhejun?"
    stored = db_session.scalars(
        select(ConversationTurn.text).where(
            ConversationTurn.session_id == call, ConversationTurn.speaker == "AGENT"
        )
    ).all()
    assert not any("[lang" in text for text in stored)  # the marker is never stored


@pytest.mark.db
def test_an_unmarked_or_unspeakable_reply_keeps_the_calls_language(
    db_session, clock, adapter, call
):
    follow = dict(language_follows_model=True)
    _open(db_session, clock, adapter, call)
    unmarked = _turn(
        db_session, clock, adapter, call, FakeLLM([reply("Ji, boliye.")]), "Hello", **follow
    )
    assert unmarked.language == "Hindi"
    assamese = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([reply("[lang: Assamese] ...")]),
        "Haan ji",
        **follow,
    )
    assert assamese.language == "Hindi"  # no voice for Assamese (plan D-8)


@pytest.mark.db
def test_by_default_the_rules_decide_and_a_marker_is_still_never_spoken(
    db_session, clock, adapter, call
):
    _open(db_session, clock, adapter, call)
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([reply("[lang: English] Sure.")]),
        "Can you tell me the price of Parachute?",
    )
    assert result.language == "Hindi"  # one English turn: the rules wait for a second
    assert result.reply == "Sure."


@pytest.mark.db
def test_the_setting_reaches_the_turn_endpoint(test_settings, db_engine, committed):
    with committed() as session, session.begin():
        call = live_session(session, "R002", at(18))
    llm = FakeLLM([Reply("[lang: Hindi] Namaste."), Reply("[lang: English] Sure, 105 rupees.")])
    settings = test_settings.model_copy(update={"language_follows_model": True})
    app = create_app(settings, clock=at(18), engine=db_engine, llm=llm)
    with TestClient(app) as client:
        opened = client.post(f"/api/v1/conversations/{call}/open").json()
        assert (opened["language"], opened["reply"]) == ("Hindi", "Namaste.")
        body = client.post(
            f"/api/v1/conversations/{call}/turns", json={"utterance": "What is the price?"}
        ).json()
        assert (body["language"], body["reply"]) == ("English", "Sure, 105 rupees.")


@pytest.mark.db
def test_following_the_model_never_asks_the_classifier(db_session, clock, adapter, call):
    """At 5 lakh calls a day an extra model call per ambiguous turn matters: the agent model
    already picks the reply's language, so the classifier is not asked."""
    asked = []

    def classify(text, candidates):
        asked.append(text)
        return Detection("English", 0.99, candidates)

    _open(db_session, clock, adapter, call)
    _turn(
        db_session,
        clock,
        adapter,
        call,
        FakeLLM([reply("[lang: Hindi] Ji.")]),
        "haan ok theek hai bro",
        language_follows_model=True,
        classify=classify,
    )
    assert asked == []


@pytest.mark.db
def test_the_language_speech_recognition_heard_reaches_the_model(db_session, clock, adapter, call):
    """STT in auto mode tells Marathi from Hindi, which share a script; the model is told."""
    from app.language.manager import SpeechLanguage

    _open(db_session, clock, adapter, call)
    llm = FakeLLM([reply("[lang: Marathi] Ho, sangto.")])
    result = _turn(
        db_session,
        clock,
        adapter,
        call,
        llm,
        "मला दहा डबे पाहिजेत",
        speech=SpeechLanguage("mr-IN", 1.0),
        language_follows_model=True,
    )
    assert "Speech recognition heard Marathi" in _system_text(llm)
    assert result.language == "Marathi"  # Hindi to Marathi in the same reply


@pytest.mark.db
def test_every_turn_writes_a_language_line_without_the_words_spoken(
    db_session, clock, adapter, call, tmp_path
):
    """Owner, 2026-12-12: a live log.txt of the language decided on each turn."""
    from app.language import turn_log
    from app.language.manager import SpeechLanguage

    path = tmp_path / "log.txt"
    turn_log.configure(str(path))
    try:
        _open(db_session, clock, adapter, call)
        _turn(
            db_session,
            clock,
            adapter,
            call,
            FakeLLM([reply("[lang: Marathi] Ho, sangto.")]),
            "मला दहा डबे पाहिजेत",
            speech=SpeechLanguage("mr-IN", 1.0),
            language_follows_model=True,
        )
    finally:
        turn_log.configure(None)
    opening, retailer_turn = path.read_text(encoding="utf-8").splitlines()
    assert "heard=none" in opening and "spoken=Hindi" in opening
    assert "heard=Marathi (ASR 1.00)" in retailer_turn
    assert "model_marked=Marathi | spoken=Marathi" in retailer_turn
    assert "changed=Hindi->Marathi (FOLLOWED, MODEL)" in retailer_turn
    text = path.read_text(encoding="utf-8")
    assert "दहा" not in text and "sangto" not in text  # never what was said
