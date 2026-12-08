"""Run the call worker in a loop (plan M7).

The dialer is the simulated FakeDialer: real telephony is M13, after the Exotel contract is
written from its official docs (spike S3). Nothing here places a real call.

Usage (from the repo root, virtualenv active, migrations applied):
    python scripts/run_worker.py [--once] [--worker-id NAME] [--poll-seconds 30]
"""

import argparse
import logging
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.campaigns.config import CampaignSettings  # noqa: E402
from app.campaigns.dialer import FakeDialer  # noqa: E402
from app.campaigns.worker import run_tick  # noqa: E402
from app.core.clock import SystemClock  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.db import make_engine, make_session_factory  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="run one pass and exit")
    parser.add_argument("--worker-id", default=f"worker-{time.time_ns() % 100000}")
    parser.add_argument("--poll-seconds", type=float, default=30.0)
    args = parser.parse_args()

    settings = get_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    clock = SystemClock(settings.business_timezone)
    campaign_settings = CampaignSettings(max_attempts=settings.max_call_attempts)
    dialer = FakeDialer()
    log = logging.getLogger("worker")
    logging.basicConfig(level=logging.INFO)

    while True:
        report = run_tick(factory, clock, campaign_settings, dialer, args.worker_id)
        log.info("tick %s", report.model_dump_json())
        if args.once:
            return 0
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
