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

Phase 4 adds two more ticks, same per-tick-own-session discipline as `odds_and_fixtures_tick`:
- Settlement + drift, hourly: grades finished fixtures' Picks (scheduler/settlement.py) then
  checks the champion's recent real-world performance for drift (monitoring/drift.py). Settlement
  runs first each tick so drift always sees the freshest settlements.
- Retrain, weekly: refits both football baselines and runs the champion/challenger gate
  (scheduler/retrain.py). Weekly per PLAN.md's "Scheduled retrain (weekly + on demand)" -- "on
  demand" is an admin command, not a scheduler job, and isn't wired here (no admin commands exist
  yet; Phase 5's bot is what would call `scheduler.retrain.retrain_football` on demand).

Phase 5 adds one more: pick generation, every 15 min -- the same cadence as odds/fixtures, since
a fixture's eligibility (scheduler/picks.py's lead window) is time-sensitive in exactly the way
settlement/drift/retrain are not. Runs after odds_and_fixtures in the same scheduler so a freshly
ingested price is available the same cycle a fixture crosses into its lead window, not one cycle
later.

Corners/cards real pricing (added 2026-12-08, `ingestion.odds_api.OddsApiEventMarketsSource`)
piggybacks on the SAME `odds_and_fixtures_tick`, right after the bulk odds fetch, rather than
getting its own scheduler job -- `_upcoming_extra_market_event_refs` below resolves which
fixtures are already inside the picks lead window (same `pick_lead_window_hours` config
scheduler/picks.py itself reads) and only fetches per-event corners/cards odds for those, since
that fetch costs one real API call per EVENT rather than the one call per sport_key every other
market rides on. Running it after the bulk fetch matters: `find_event_id` below needs the h2h
OddsHistory rows that fetch just wrote to resolve a Fixture to The Odds API's own event id.

Every big league, not just Premier League (added 2026-12-08, per your "I want every big league to
be posted" request): `picks_generation_tick` and `weekly_retrain_tick` both loop over
`scheduler.picks.TRACKED_COMPETITION_CODES` now, one call per competition, instead of calling
`generate_picks_for_upcoming`/`retrain_football` once with no competition override (which always
meant Premier League alone, scheduler/picks.py's and scheduler/retrain.py's old default). Same for
`_upcoming_extra_market_event_refs`. A competition with no promoted champion yet (not enough
ingested history to win its own promotion gate) simply produces no picks for that tick -- the
same fail-safe `predict_live_match` already relies on, now exercised per-competition.

Diagnostic probe (added 2026-12-10): on Railway, this container has died silently somewhere between
alembic's migration finishing and this module's own "scheduler starting" log line -- no traceback,
no nonzero CPU/memory ever recorded, reproduced across 4 separate fresh deploys. A bare print() right
here, before any import that could itself hang or OOM, is the cheapest way to tell "never even started
this file" apart from "died partway through the import chain" on the next deploy.
"""
print("scheduler/jobs.py: module execution starting (diagnostic probe)", flush=True)

from datetime import datetime, timedelta, timezone

from apscheduler.schedulers.blocking import BlockingScheduler

from config import get_float
from db.models import Fixture
from db.session import get_session
from ingestion.api_football import api_football_source
from ingestion.event_linking import find_event_id
from ingestion.football_data import football_data_source
from ingestion.odds_api import SPORT_KEY_BY_COMPETITION_CODE, event_markets_source, football_source, ufc_source
from logging_setup import get_logger
from monitoring.drift import check_drift
from scheduler.picks import DEFAULT_LEAD_WINDOW_HOURS, TRACKED_COMPETITION_CODES, generate_picks_for_upcoming
from scheduler.retrain import retrain_football
from scheduler.settlement import settle_pending_picks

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


def _upcoming_extra_market_event_refs(db) -> list[tuple[str, str]]:
    """`(sport_key, odds_api_event_id)` pairs for fixtures about to enter scheduler/picks.py's own
    lead window -- scoped to every competition in `scheduler.picks.TRACKED_COMPETITION_CODES`, not
    just Premier League (see that constant's own docstring for why that list, not
    ingestion.football_data.COMPETITIONS, is the right scope here too). A fixture that hasn't been
    linked to an odds-api event yet (no h2h rows observed close enough to its kickoff) is silently
    skipped -- there's no event id to call the per-event endpoint with, and that's the normal state
    for a fixture odds_api.py hasn't captured h2h for yet, never an error."""
    lead_window_hours = get_float(db, "pick_lead_window_hours", DEFAULT_LEAD_WINDOW_HOURS)
    now = datetime.now(timezone.utc)
    cutoff = now + timedelta(hours=lead_window_hours)
    fixtures = (
        db.query(Fixture)
        .filter(
            Fixture.sport == "football", Fixture.competition_code.in_(TRACKED_COMPETITION_CODES),
            Fixture.status == "SCHEDULED", Fixture.kickoff_utc > now, Fixture.kickoff_utc <= cutoff,
        )
        .all()
    )

    refs = []
    for fixture in fixtures:
        sport_key = SPORT_KEY_BY_COMPETITION_CODE.get(fixture.competition_code)
        if sport_key is None:
            continue
        event_id = find_event_id(db, "football", fixture.home_name, fixture.away_name, fixture.kickoff_utc)
        if event_id is not None:
            refs.append((sport_key, event_id))
    return refs


def odds_and_fixtures_tick() -> None:
    db = get_session()
    try:
        football_source().run(db)
        ufc_source().run(db)
        football_data_source().run(db)

        event_refs = _upcoming_extra_market_event_refs(db)
        if event_refs:
            event_markets_source().run(db, event_refs=event_refs)

        if _match_day_soon(db):
            api_football_source().run(db)
        else:
            logger.info("skipping api_football tick -- nothing scheduled soon", extra={"fields": {}})
    finally:
        db.close()


def picks_generation_tick() -> None:
    db = get_session()
    try:
        created = []
        for competition_code in TRACKED_COMPETITION_CODES:
            created.extend(generate_picks_for_upcoming(db, competition_code=competition_code))
        logger.info(
            "picks generation tick complete",
            extra={"fields": {"created": len(created), "event_ids": [p.event_id for p in created]}},
        )
    finally:
        db.close()


def settlement_and_drift_tick() -> None:
    db = get_session()
    try:
        settled = settle_pending_picks(db)
        report = check_drift(db)
        logger.info(
            "settlement_and_drift tick complete",
            extra={"fields": {"settled": settled, "drift_report": report}},
        )
    finally:
        db.close()


def weekly_retrain_tick() -> None:
    db = get_session()
    try:
        runs = []
        for competition_code in TRACKED_COMPETITION_CODES:
            runs.extend(retrain_football(db, competition_code=competition_code))
        logger.info(
            "weekly retrain tick complete",
            extra={"fields": {"runs": [{"model_id": r.model_id, "promoted": r.promoted, "result": r.result} for r in runs]}},
        )
    finally:
        db.close()


def build_scheduler() -> BlockingScheduler:
    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        odds_and_fixtures_tick, "interval", minutes=15,
        id="odds_and_fixtures", next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        picks_generation_tick, "interval", minutes=15,
        id="picks_generation", next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        settlement_and_drift_tick, "interval", hours=1,
        id="settlement_and_drift", next_run_time=datetime.now(timezone.utc),
    )
    scheduler.add_job(
        weekly_retrain_tick, "cron", day_of_week="mon", hour=3, minute=0,
        id="weekly_retrain",
    )
    return scheduler


if __name__ == "__main__":
    logger.info("scheduler starting", extra={"fields": {}})
    build_scheduler().start()
