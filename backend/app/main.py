"""FastAPI application factory for the modular monolith (ADR-010).

Dependencies that tests need to replace (settings, clock, database engine) are passed in
and stored on `app.state`, rather than read from module globals.
"""

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import Engine

from app.agent.language_classifier import LLMLanguageClassifier
from app.agent.llm import LLM
from app.agent.providers.factory import build_llm
from app.api import calls, conversations, health, orders, reports, telephony
from app.api.orders import retry_pending_submissions_once
from app.core.clock import Clock, SystemClock
from app.core.config import Settings, get_settings
from app.core.db import make_engine, make_session_factory
from app.core.errors import register_error_handlers
from app.core.logging import configure_logging
from app.core.middleware import CorrelationIdMiddleware
from app.language import turn_log
from app.language.manager import Classifier
from app.orders.adapters import DistributorOrderAdapter, MockOrderAdapter
from app.telephony.client import ExotelClient, TelephonyClient, TwilioClient
from app.telephony.service import phone_enabled, twilio_credentials

STATIC_DIR = Path(__file__).with_name("static")

API_PREFIX = "/api/v1"


@asynccontextmanager
async def _lifespan(app: FastAPI):
    """Background work for the app's lifetime: retrying unanswered order submissions (M12)."""
    seconds = app.state.settings.submission_retry_seconds
    task = asyncio.create_task(_retry_submissions_forever(app, seconds)) if seconds else None
    try:
        yield
    finally:
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def _retry_submissions_forever(app: FastAPI, seconds: float) -> None:
    log = logging.getLogger("app.orders.retry")
    while True:
        await asyncio.sleep(seconds)
        try:
            results = await asyncio.to_thread(retry_pending_submissions_once, app)
            if results:
                log.info("submission_retry", extra={"results": results})
        except Exception:
            log.exception("submission_retry_failed")


def _telephony_client(settings: Settings) -> TelephonyClient | None:
    """The configured phone provider's client, or None when its settings are incomplete."""
    if not phone_enabled(settings):
        return None
    if settings.telephony_provider == "twilio":
        username, password, account_sid = twilio_credentials(settings)
        return TwilioClient(username=username, password=password, account_sid=account_sid)
    return ExotelClient(
        api_key=settings.exotel_api_key.get_secret_value(),
        api_token=settings.exotel_api_token.get_secret_value(),
        account_sid=settings.exotel_account_sid,
        subdomain=settings.exotel_subdomain,
    )


def create_app(
    settings: Settings | None = None,
    *,
    clock: Clock | None = None,
    engine: Engine | None = None,
    llm: LLM | None = None,
    language_classifier: Classifier | None = None,
    order_adapter: DistributorOrderAdapter | None = None,
    telephony_client: TelephonyClient | None = None,
    turn_timeout_seconds: float = 8.0,
    store_transcript: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(title="Marico AI Telecalling Agent", version="0.1.0", lifespan=_lifespan)
    app.state.settings = settings
    app.state.clock = clock or SystemClock(settings.business_timezone)
    app.state.engine = engine or make_engine(settings.database_url)
    app.state.session_factory = make_session_factory(app.state.engine)
    # The brain comes from settings (ADR-019). With BRAIN=none every turn gets the fallback.
    app.state.llm = llm or build_llm(settings)  # BRAIN=none gives NullLLM
    # The LanguageManager's model fallback (ADR-015) is its own client of the configured
    # brain, so a scripted test model is never asked to classify; BRAIN=none has none.
    app.state.language_classifier = language_classifier or (
        LLMLanguageClassifier(build_llm(settings)) if settings.brain != "none" else None
    )
    app.state.order_adapter = order_adapter or MockOrderAdapter()
    # Phone calls (M13): the Exotel client when its settings are present, else none.
    app.state.telephony_client = telephony_client or _telephony_client(settings)
    app.state.turn_timeout_seconds = turn_timeout_seconds
    app.state.store_transcript = store_transcript
    app.state.language_follows_model = settings.language_follows_model
    turn_log.configure(settings.language_log_file or None)

    app.add_middleware(CorrelationIdMiddleware)
    register_error_handlers(app)

    app.include_router(health.router)
    app.include_router(conversations.router, prefix=API_PREFIX)
    app.include_router(calls.router, prefix=API_PREFIX)
    app.include_router(orders.router, prefix=API_PREFIX)
    app.include_router(reports.router, prefix=API_PREFIX)
    app.include_router(telephony.api, prefix=API_PREFIX)
    app.include_router(telephony.exotel_routes)
    app.include_router(telephony.twilio_routes)
    _include_voice(app)

    @app.get("/demo", include_in_schema=False)
    def demo_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "demo.html")

    @app.get("/call", include_in_schema=False)
    def call_page() -> FileResponse:
        """The demo: pick a retailer, start a voice or text call, watch the backend state."""
        return FileResponse(STATIC_DIR / "call.html")

    @app.get("/reports", include_in_schema=False)
    def reports_page() -> FileResponse:
        """Campaign metrics with filters, and the trace of one call (M14)."""
        return FileResponse(STATIC_DIR / "reports.html")

    @app.get("/orders", include_in_schema=False)
    def orders_page() -> FileResponse:
        """Every order placed through a call, newest first, with its items."""
        return FileResponse(STATIC_DIR / "orders.html")

    # The demo page's icons (exported from its Figma design).
    app.mount("/static/call", StaticFiles(directory=STATIC_DIR / "call"), name="call-assets")
    return app


def _include_voice(app: FastAPI) -> None:
    """Browser voice needs Pipecat (`.[voice]`), which cannot load on the Windows dev machine
    (ADR-017 amendment). Without it the app runs with the text channel only."""
    try:
        from app.api import voice
    except ImportError:
        logging.getLogger(__name__).info("voice_disabled", extra={"reason": "pipecat missing"})
        app.state.voice_enabled = False
        return
    app.state.voice_enabled = True
    app.include_router(voice.router, prefix=API_PREFIX)

    @app.get("/voice", include_in_schema=False)
    def voice_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "voice.html")
