"""A live, human-readable log of the language decided on every conversation turn.

One line per turn, appended to a file (`LANGUAGE_LOG_FILE`, e.g. logs/log.txt) and flushed at
once, so it can be followed while a call is running. It names languages, sources and
confidence only: never what was said, the retailer or any contact ID (project rule: never log
transcript text or contact IDs).

    2026-12-12T10:31:02+05:30 | session=SESSION_AB12 | turn=3 | heard=Marathi (ASR 1.00) |
    model_marked=Marathi | spoken=Marathi | changed=Hindi->Marathi (FOLLOWED, MODEL)
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_LOGGER_NAME = "marico.language_turns"
_log = logging.getLogger(_LOGGER_NAME)
_log.propagate = False  # a file of its own, not mixed into the application log
_log.setLevel(logging.INFO)


@dataclass(frozen=True)
class TurnLanguage:
    """What was decided about the language on one turn."""

    session_id: str
    turn_no: int
    at: datetime
    heard: str | None  # the language detected in the retailer's words (None: opening, or no signal)
    heard_source: str | None  # REQUEST | ASR | TEXT | MODEL
    heard_confidence: float | None
    model_marked: str | None  # the language the agent model marked its reply with
    spoken: str  # the language of this reply and the voice
    changed_from: str | None
    change_reason: str | None
    change_source: str | None
    unsupported: str | None
    corrected_from: str | None = None  # the model's reply was in this language; redone in `spoken`
    kept_against: str | None = None  # the retailer spoke this, the model would not reply in it


def configure(path: str | None) -> None:
    """Send the log to `path` (created with its folder), or switch it off when empty."""
    for handler in list(_log.handlers):
        _log.removeHandler(handler)
        handler.close()
    if not path:
        return
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(target, mode="a", encoding="utf-8")  # flushes every record
    handler.setFormatter(logging.Formatter("%(message)s"))
    _log.addHandler(handler)


def format_line(turn: TurnLanguage) -> str:
    heard = "none"
    if turn.heard:
        confidence = f" {turn.heard_confidence:.2f}" if turn.heard_confidence is not None else ""
        heard = f"{turn.heard} ({turn.heard_source or 'TEXT'}{confidence})"
    parts = [
        turn.at.isoformat(timespec="seconds"),
        f"session={turn.session_id}",
        f"turn={turn.turn_no}",
        f"heard={heard}",
        f"model_marked={turn.model_marked or 'none'}",
        f"spoken={turn.spoken}",
    ]
    if turn.changed_from:
        parts.append(
            f"changed={turn.changed_from}->{turn.spoken} "
            f"({turn.change_reason or '?'}, {turn.change_source or '?'})"
        )
    if turn.corrected_from:
        parts.append(f"corrected={turn.corrected_from}->{turn.spoken} (reply redone)")
    if turn.kept_against:
        parts.append(f"disagreement_kept={turn.kept_against} spoken, replied in {turn.spoken}")
    if turn.unsupported:
        parts.append(f"cannot_speak={turn.unsupported}")
    return " | ".join(parts)


def log_turn(turn: TurnLanguage) -> None:
    """Write one line. A failure to write never breaks a call."""
    if not _log.handlers:
        return
    try:
        _log.info(format_line(turn))
    except Exception:  # noqa: BLE001 - logging must not affect the conversation
        logging.getLogger(__name__).exception("language_turn_log_failed")
