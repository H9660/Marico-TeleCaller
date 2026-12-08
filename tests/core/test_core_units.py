"""Pure unit tests for clock, IDs and JSON logging (no database)."""

import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from app.core.clock import FixedClock, SystemClock
from app.core.ids import IdPrefix, new_id
from app.core.logging import JsonFormatter, reset_correlation_id, set_correlation_id


def test_fixed_clock_interprets_naive_time_in_business_timezone():
    clock = FixedClock(datetime(2026, 12, 8, 23, 30))
    assert clock.now().tzinfo == ZoneInfo("Asia/Kolkata")
    assert clock.today().isoformat() == "2026-12-08"


def test_fixed_clock_converts_aware_time_to_business_timezone():
    # 20:00 UTC on 8 Dec is 01:30 IST on 9 Dec: "today" must follow IST.
    clock = FixedClock(datetime(2026, 12, 8, 20, 0, tzinfo=ZoneInfo("UTC")))
    assert clock.today().isoformat() == "2026-12-09"


def test_system_clock_is_timezone_aware():
    now = SystemClock("Asia/Kolkata").now()
    assert now.utcoffset() is not None
    assert now.utcoffset().total_seconds() == 5.5 * 3600


def test_ids_have_prefix_and_are_unique():
    ids = {new_id(IdPrefix.ORDER_DRAFT) for _ in range(1000)}
    assert len(ids) == 1000
    assert all(i.startswith("DRAFT_") and len(i) == len("DRAFT_") + 16 for i in ids)


def test_json_log_line_carries_correlation_id_and_extras():
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "tool called", None, None)
    record.tool = "check_inventory"
    token = set_correlation_id("TRACE_123")
    try:
        line = json.loads(JsonFormatter().format(record))
    finally:
        reset_correlation_id(token)

    assert line["message"] == "tool called"
    assert line["correlation_id"] == "TRACE_123"
    assert line["tool"] == "check_inventory"
    assert line["level"] == "INFO"
