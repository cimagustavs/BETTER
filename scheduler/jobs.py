"""Scheduler skeleton (Phase 1) -- wires the ingestion sources built so far onto a cadence.

Each tick opens its own DB session and runs every source through `IngestionSource.run()`, which
already isolates per-source failures (ingestion/base.py): one source erroring never skips the
others or crashes the loop.

Cadence, per PLAN.md section 1:
- Odds (football + UFC) and fixtures/results: every 15 min. football-data.org's FINISHED-status
  query already covers "just-finished" matches on every call, so there's no separate
  post-event-only step to add yet.
- API-Football (lineups/injuries) only actually fires when something is scheduled soon -- its
  free-tier daily quota is scarce, and there's nothing to look up lineups for on a quiet day.

Team/fighter stats (daily, per PLAN.md) aren't wired here: computing them needs features/, which
is Phase 2. Wiring an empty stats job now would just be dead code.
"""
from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.blocking import BlockingScheduler

from db.models import Fixture
from db.session import get_session
from ingestion.api_football import api_football_source
from ingestion.football_data import football_data_source
from ingestion.odds_api import football_source, ufc_source
from logging_setup import get_logger

logger = get_logger(__name__)

MATCH_DAY_WINDOW = timedelta(hours=36)  # "today" plus kickoffs just past midnight UTC


def _match_day_soon(db) -> bool:
    """True if any tracked competition has a fixture kicking off within MATCH_DAY_WINDOW."""
    now = datetime.now(timezone.utc)
    return db.query(Fixture).filter(
        Fixture.status == "SCHEDULED",
        Fixture.kickoff_utc >= now,
        Fixture.kickoff_utc <= now + MATCH_DAY_WINDOW,
    ).first() is not None


def odds_and_fixtures_tick() -> None:
    db = get_session()
    try:
        football_source().run(db)
        ufc_source().run(db)
        football_data_source().run(db)

        if _match_day_soon(db):
            api_football_source().run(db)
        else:
            logger.info("skipping api_football tick -- nothing scheduled soon", extra={"fields": {}})
    finally:
        db.close()


def build_scheduler() -> BlockingScheduler:
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        odds_and_fixtures_tick, "interval", minutes=15,
        id="odds_and_fixtures", next_run_time=datetime.now(timezone.utc),
    )
    return scheduler


if __name__ == "__main__":
    logger.info("scheduler starting", extra={"fields": {}})
    build_scheduler().start()
