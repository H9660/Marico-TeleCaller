"""The live per-turn language log: language names only, never what was said."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.language import turn_log
from app.language.turn_log import TurnLanguage, format_line

IST = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 12, 12, 10, 31, 2, tzinfo=IST)


def _turn(**overrides) -> TurnLanguage:
    fields = dict(
        session_id="SESSION_AB12",
        turn_no=3,
        at=NOW,
        heard="Marathi",
        heard_source="ASR",
        heard_confidence=1.0,
        model_marked="Marathi",
        spoken="Marathi",
        changed_from=None,
        change_reason=None,
        change_source=None,
        unsupported=None,
    )
    return TurnLanguage(**(fields | overrides))


def test_a_line_names_what_was_heard_what_the_model_marked_and_what_is_spoken():
    assert format_line(_turn()) == (
        "2026-12-12T10:31:02+05:30 | session=SESSION_AB12 | turn=3 | "
        "heard=Marathi (ASR 1.00) | model_marked=Marathi | spoken=Marathi"
    )


def test_a_change_of_language_says_from_where_and_why():
    line = format_line(_turn(changed_from="Hindi", change_reason="FOLLOWED", change_source="MODEL"))
    assert line.endswith("changed=Hindi->Marathi (FOLLOWED, MODEL)")


def test_an_opening_turn_and_an_unsupported_language_are_readable():
    opening = format_line(_turn(heard=None, heard_source=None, model_marked=None, spoken="Hindi"))
    assert "heard=none | model_marked=none | spoken=Hindi" in opening
    assert "cannot_speak=Assamese" in format_line(_turn(unsupported="Assamese"))


def test_lines_are_appended_and_readable_at_once(tmp_path):
    path = tmp_path / "logs" / "log.txt"  # the folder is created
    turn_log.configure(str(path))
    try:
        turn_log.log_turn(_turn(turn_no=1))
        assert path.read_text(encoding="utf-8").count("\n") == 1  # flushed, no close needed
        turn_log.log_turn(_turn(turn_no=2))
        assert [ln.split(" | ")[2] for ln in path.read_text("utf-8").splitlines()] == [
            "turn=1",
            "turn=2",
        ]
    finally:
        turn_log.configure(None)


def test_with_no_file_configured_nothing_is_written_and_nothing_fails(tmp_path):
    turn_log.configure(None)
    turn_log.log_turn(_turn())  # no handler: a no-op


@pytest.mark.parametrize("path", ["", None])
def test_an_empty_path_switches_the_log_off(path):
    turn_log.configure(path)
    turn_log.log_turn(_turn())
