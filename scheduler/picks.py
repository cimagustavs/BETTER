"""Phase 5's "Pick generation" box: turns `models/live.py`'s live predictions into real `Pick`
rows. Scans upcoming fixtures whose kickoff has just crossed under an admin-tunable lead window
(mirrors the old signal_bot.py's `SOCCER_LEAD_TIME_SECONDS` idea -- post once a match is close
enough that the model's inputs and the market's price are both near-final, not days out), checks
the model's strongest 1X2 outcome for a real edge via `models/ev.py`, sizes the stake via
`models/kelly.py`, and assigns a confidence tier from the model's own probability for that
outcome -- the admin-tunable successor to signal_bot.py's hardcoded `PREMIUM_THRESHOLD`.

Scope, honestly: only the three h2h outcomes (home_win/draw/away_win) ever get checked for a real
price, same documented limitation `models/ev.py` and `scheduler/settlement.py` already carry --
`ingestion/odds_api.py` only ever ingests the "h2h" market. `models/live.py`'s over/under and BTTS
numbers are real, calibrated model output, but this job doesn't turn them into Picks: there is no
real odds_history price to check them against yet, so a Pick on "over 2.5" would be a stake sized
against a market nobody actually checked. Extending this once over/under odds are ingested is
future work, not a bug in this pass.

One Pick per fixture, not one per market: a fixture that already has ANY Pick row (regardless of
market) is skipped entirely on later ticks, so the job never second-guesses which outcome was
"the" pick for a match it already priced. Respects `monitoring.drift.is_paused()`: when the drift
monitor has auto-paused picks, this job generates nothing -- that is the whole point of the flag
(monitoring/drift.py's own docstring says Phase 5's picks pipeline is what checks it).

`Pick`'s own uniqueness constraint on (sport, event_id, market) means re-running this job is
always safe even if the per-fixture pre-check above somehow missed a race -- the insert would
simply fail instead of duplicating a price, though in this single-process scheduler the pre-check
is what's actually relied on.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from config import get_float
from db.models import Fixture, Pick
from models import registry
from models.ev import check_edge
from models.kelly import DEFAULT_KELLY_CAP, DEFAULT_KELLY_FRACTION, stake_fraction
from models.live import predict_live_match
from monitoring.drift import is_paused
from logging_setup import get_logger

logger = get_logger(__name__)

DEFAULT_LEAD_WINDOW_HOURS = 2.0  # a fixture becomes eligible once its kickoff drops under this
DEFAULT_MIN_EDGE = 0.03          # model_prob - market_implied_prob must clear this to post at all
DEFAULT_GOLD_CONFIDENCE = 0.55   # model_prob >= this -> "gold" (mirrors old PREMIUM_THRESHOLD)
DEFAULT_SILVER_CONFIDENCE = 0.45  # model_prob >= this (but below gold) -> "silver"; else "free"
PRIMARY_COMPETITION_CODE = "PL"  # same documented single-competition scope as scheduler/retrain.py


def _assign_tier(db: Session, model_prob: float) -> str:
    gold = get_float(db, "gold_confidence_threshold", DEFAULT_GOLD_CONFIDENCE)
    silver = get_float(db, "silver_confidence_threshold", DEFAULT_SILVER_CONFIDENCE)
    if model_prob >= gold:
        return "gold"
    if model_prob >= silver:
        return "silver"
    return "free"


def _best_h2h_market(prediction) -> tuple[str, float]:
    """The single highest-probability 1X2 outcome -- the only candidate this job ever prices,
    since a fixture gets at most one Pick (see module docstring)."""
    options = {"home_win": prediction.home_win, "draw": prediction.draw, "away_win": prediction.away_win}
    market = max(options, key=options.get)
    return market, options[market]


def _upcoming_fixtures(db: Session, sport: str, competition_code: str, lead_window_hours: float) -> list[Fixture]:
    now = datetime.now(timezone.utc)
    cutoff = now + timedelta(hours=lead_window_hours)
    return (
        db.query(Fixture)
        .filter(
            Fixture.sport == sport, Fixture.competition_code == competition_code,
            Fixture.status == "SCHEDULED",
            Fixture.kickoff_utc > now, Fixture.kickoff_utc <= cutoff,
        )
        .all()
    )


def _already_priced(db: Session, sport: str, event_id: str) -> bool:
    return db.query(Pick.id).filter(Pick.sport == sport, Pick.event_id == event_id).first() is not None


def generate_picks_for_upcoming(
    db: Session, sport: str = "football", competition_code: str = PRIMARY_COMPETITION_CODE,
) -> list[Pick]:
    """One pick-generation tick. Returns the Picks actually created this tick -- an empty list is
    the normal "nothing new to post yet" outcome (paused, no champion, no real price, edge too
    thin, or every eligible fixture already priced), never an error."""
    if is_paused(db):
        logger.info("picks generation skipped -- picks_paused is set", extra={"fields": {"sport": sport}})
        return []

    lead_window_hours = get_float(db, "pick_lead_window_hours", DEFAULT_LEAD_WINDOW_HOURS)
    min_edge = get_float(db, "min_edge", DEFAULT_MIN_EDGE)
    kelly_fraction = get_float(db, "kelly_fraction", DEFAULT_KELLY_FRACTION)
    kelly_cap = get_float(db, "kelly_cap", DEFAULT_KELLY_CAP)

    created: list[Pick] = []
    for fixture in _upcoming_fixtures(db, sport, competition_code, lead_window_hours):
        if _already_priced(db, sport, fixture.source_event_id):
            continue

        prediction = predict_live_match(db, competition_code, fixture.home_name, fixture.away_name)
        if prediction is None:
            continue

        market, model_prob = _best_h2h_market(prediction)
        edge_result = check_edge(
            db, sport, fixture.home_name, fixture.away_name, fixture.kickoff_utc, market, model_prob,
        )
        if edge_result is None or edge_result.edge < min_edge:
            continue

        poisson_champion = registry.get_champion(db, sport, "poisson_elo_form")
        stake = stake_fraction(model_prob, edge_result.book_price, fraction=kelly_fraction, cap=kelly_cap)
        tier = _assign_tier(db, model_prob)

        pick = Pick(
            sport=sport, event_id=fixture.source_event_id, market=market,
            model_id=poisson_champion.id if poisson_champion else None, model_prob=model_prob,
            book_price=edge_result.book_price, book_name=edge_result.book_name,
            edge=edge_result.edge, kelly_stake=stake, tier=tier,
        )
        db.add(pick)
        created.append(pick)
        logger.info(
            "pick generated",
            extra={"fields": {
                "event_id": fixture.source_event_id, "market": market, "model_prob": model_prob,
                "edge": edge_result.edge, "tier": tier, "kelly_stake": stake,
            }},
        )

    db.commit()
    return created
