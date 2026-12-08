"""FastAPI application factory for the modular monolith (ADR-010).

Dependencies that tests need to replace (settings, clock, database engine) are passed in
and stored on `app.state`, rather than read from module globals.
"""

from fastapi import FastAPI
from sqlalchemy import Engine

from app.api import health
from app.core.clock import Clock, SystemClock
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_session_factory
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import CorrelationIdMiddleware

API_PREFIX = "/api/v1"


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    engine: Engine | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(title="Marico AI Telecalling Agent", version="0.1.0")
    app.state.settings = settings
    app.state.clock = clock or SystemClock(settings.business_timezone)
    app.state.engine = engine or make_engine(settings.database_url)
    app.state.session_factory = make_session_factory(app.state.engine)

    app.add_middleware(CorrelationIdMiddleware)
    register_error_handlers(app)

    app.include_router(health.router)
    return app
