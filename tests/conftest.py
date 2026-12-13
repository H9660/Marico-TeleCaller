"""Shared fixtures.

Database tests use TEST_DATABASE_URL (a separate `marico_test` database). The schema is
rebuilt from Alembic migrations once per test session, so migrations are exercised too.
If the database is unreachable, `db` tests are skipped, unless REQUIRE_DB=1 (CI), in
which case they fail.
"""

import os
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.core.clock import FixedClock
from app.core.config import Settings
from app.core.db import database_is_reachable, make_engine, make_session_factory
from app.ingestion.service import ingest_workbook
from app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
WORKBOOK_PATH = ROOT / "docs" / "Marico_Synthetic_Data.xlsx"
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+psycopg://marico:marico@localhost:5432/marico_test"
)
# Pinned date for deterministic tests (plan A-10); matches the workbook snapshot date.
PINNED_NOW = datetime(2026, 11, 20, 11, 0, 0)


def run_migrations(engine: Engine) -> None:
    cfg = Config(str(ROOT / "backend" / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "backend" / "migrations"))
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    # brain="none": tests never reach a real model, whatever .env says (live tests opt in).
    # The phone and cost rates are off too: a developer's .env must not leak in.
    return Settings(
        app_env="test",
        database_url=TEST_DATABASE_URL,
        log_level="WARNING",
        brain="none",
        twilio_sid=None,
        twilio_client_secret=None,
        twilio_auth_token=None,
        twilio_account_sid=None,
        twilio_from_number=None,
        exotel_api_key=None,
        exotel_api_token=None,
        exotel_account_sid=None,
        exotel_caller_id=None,
        phone_test_numbers={},
        public_base_url=None,
        cost_per_call_minute_inr=None,
        cost_per_agent_turn_inr=None,
        cost_per_text_turn_inr=None,
    )


@pytest.fixture
def fixed_clock() -> FixedClock:
    return FixedClock(PINNED_NOW)


@pytest.fixture(scope="session")
def db_engine(test_settings: Settings) -> Iterator[Engine]:
    engine = make_engine(test_settings.database_url)
    if not database_is_reachable(engine):
        engine.dispose()
        message = f"test database unreachable at {TEST_DATABASE_URL}; run `docker compose up -d db`"
        if os.environ.get("REQUIRE_DB") == "1":
            pytest.fail(message)
        pytest.skip(message)
    run_migrations(engine)
    # Seed the reference data once; each test's own changes are rolled back.
    with make_session_factory(engine)() as session, session.begin():
        ingest_workbook(session, WORKBOOK_PATH)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(db_engine: Engine) -> Iterator[Session]:
    """A session whose work is rolled back after each test."""
    connection = db_engine.connect()
    transaction = connection.begin()
    session = make_session_factory(connection)(join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def client(test_settings: Settings, fixed_clock: FixedClock) -> Iterator[TestClient]:
    """App client that does not require a database."""
    app = create_app(test_settings, clock=fixed_clock)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def db_client(
    test_settings: Settings, fixed_clock: FixedClock, db_engine: Engine
) -> Iterator[TestClient]:
    app = create_app(test_settings, clock=fixed_clock, engine=db_engine)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def count_queries(db_session):
    """Usage: `with count_queries() as counter: ...; assert counter.n == 2`."""
    from contextlib import contextmanager

    from sqlalchemy import event

    @contextmanager
    def _counting():
        class Counter:
            n = 0

        def _on_execute(*_args, **_kwargs):
            Counter.n += 1

        connection = db_session.connection()
        event.listen(connection, "before_cursor_execute", _on_execute)
        try:
            yield Counter
        finally:
            event.remove(connection, "before_cursor_execute", _on_execute)

    return _counting


# --- shared campaign fixtures (committed data for worker tests) --------------------------


@pytest.fixture
def settings():
    from datetime import timedelta

    from app.campaigns.config import CampaignSettings

    return CampaignSettings(
        max_attempts=3, retry_backoff=timedelta(hours=2), lease=timedelta(minutes=5), claim_batch=10
    )


@pytest.fixture
def committed(db_engine):
    """Session factory over COMMITTED data. Afterwards: campaign rows removed, workbook reloaded."""
    from sqlalchemy import text

    from app.core.db import make_session_factory
    from app.ingestion.service import ingest_workbook

    factory = make_session_factory(db_engine)
    yield factory
    with db_engine.begin() as conn:
        for table in (
            "tool_call_logs",
            "sentiment_events",
            "suggestion_logs",
            "conversation_turns",
            "conversations",
            "language_events",
            "voice_turns",
            "telephony_events",
            "telephony_calls",
            "call_languages",
            "callbacks",
            "escalations",
            "market_insights",
            "call_sessions",
            "call_attempts",
            "call_jobs",
            "campaigns",
        ):
            conn.execute(text(f"DELETE FROM {table}"))
        conn.execute(text("DELETE FROM order_complaints"))  # references orders
        conn.execute(text("DELETE FROM orders"))
        conn.execute(text("DELETE FROM order_confirmations"))
        conn.execute(text("DELETE FROM order_drafts"))
    with factory() as session, session.begin():
        ingest_workbook(session, WORKBOOK_PATH)
