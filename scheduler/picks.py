"""Phase 5's "Pick generation" box: turns `models/live.py`'s live predictions into real `Pick`
rows. Scans upcoming fixtures whose kickoff has just crossed under an admin-tunable lead window
(mirrors the old signal_bot.py's `SOCCER_LEAD_TIME_SECONDS` idea -- post once a match is close
enough that the model's inputs and the market's price are both near-final, not days out), checks
each candidate market's own probability for a real edge via `models/ev.py`, sizes the stake via
`models/kelly.py`, and assigns a confidence tier from the model's own probability for that
outcome -- the admin-tunable successor to signal_bot.py's hardcoded `PREMIUM_THRESHOLD`.

**Every market this job is willing to check a real price for, not just the winner** (changed
2026-12-08, per your "every single bet analysed... not only under over or winner" request, and
widened the same day to Asian handicap per your "go further with all the bets it analyses"
request, then again to corners and cards once `ingestion/odds_api.OddsApiEventMarketsSource` gave
either a real price): h2h (home_win/draw/away_win), every over/under line `models/live.py` reports
a number for, BTTS, handicap (half-goal lines only -- see `football_poisson_elo.HANDICAP_LINES`),
and total corners/total cards (`_corners_candidates`/`_cards_candidates` -- both frequently empty
right now, same real-data gap their own baseline modules document).
`_candidate_markets` builds one candidate per *independent* market -- the two sides of the same
market (home_win vs. draw vs. away_win; over 2.5 vs. under 2.5; btts_yes vs. btts_no; home -1.5 vs.
away +1.5) are mutually exclusive descriptions of one bet, so only the stronger side of each is
ever a candidate; different over/under or handicap LINES (1.5 vs. 2.5 vs. 3.5) are genuinely
separate markets and can each independently clear the edge threshold. "If it is worth it" (your
words) maps directly onto the existing `min_edge` check already used for h2h -- no new threshold
concept, every candidate is gated the same way. Whole-number and quarter handicap lines are still
NOT candidates (no model output for them exists -- they can push/split a stake, which this pass
doesn't model; see `football_poisson_elo.HANDICAP_LINES`'s own comment).

A fixture can now get more than one Pick per tick -- up to one per independent market above, never
two Picks on opposite sides of the same market. `_already_priced` checks per (sport, event_id,
market), not per-fixture, so an existing Pick on one market never blocks pricing a different one.
Respects `monitoring.drift.is_paused()`: when the drift monitor has auto-paused picks, this job
generates nothing -- that is the whole point of the flag (monitoring/drift.py's own docstring says
Phase 5's picks pipeline is what checks it).

`Pick`'s own uniqueness constraint on (sport, event_id, market) means re-running this job is
always safe even if the per-market pre-check above somehow missed a race -- the insert would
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
PRIMARY_COMPETITION_CODE = "PL"  # this function's own default when called for a single competition
# Every competition pick generation + retraining actively runs for (added 2026-12-08, per your "I
# want every big league to be posted" request) -- scheduler/jobs.py loops over this, not just
# PRIMARY_COMPETITION_CODE, for both picks_generation_tick and weekly_retrain_tick. Deliberately a
# separate, hand-maintained list from ingestion/football_data.py's COMPETITIONS (which is every
# competition we *ingest* fixtures/results for): ingesting a new competition should be a free,
# unconditional data-coverage decision, but actively retraining a champion and posting real picks
# for one is a deliberate choice that should happen once it has comparable backtested history, not
# silently the moment ingestion adds a new code. Today the two lists happen to have the same
# members; add to this one only when that's actually been decided, not just because
# football_data.py already fetches it.
TRACKED_COMPETITION_CODES = ("PL", "PD", "SA", "BL1", "FL1", "CL", "WC")


def _assign_tier(db: Session, model_prob: float) -> str:
    gold = get_float(db, "gold_confidence_threshold", DEFAULT_GOLD_CONFIDENCE)
    silver = get_float(db, "silver_confidence_threshold", DEFAULT_SILVER_CONFIDENCE)
    if model_prob >= gold:
        return "gold"
    if model_prob >= silver:
        return "silver"
    return "free"


def _h2h_candidate(prediction) -> tuple[str, float]:
    """The single highest-probability 1X2 outcome -- home_win/draw/away_win are mutually
    exclusive descriptions of the same match result, so only the strongest is ever a candidate."""
    options = {"home_win": prediction.home_win, "draw": prediction.draw, "away_win": prediction.away_win}
    market = max(options, key=options.get)
    return market, options[market]


def _btts_candidate(prediction) -> tuple[str, float]:
    """Best of "both teams score" vs. "at least one doesn't" -- the two outcomes of one market,
    same reasoning as `_h2h_candidate`."""
    if prediction.btts_yes >= 0.5:
        return "btts_yes", prediction.btts_yes
    return "btts_no", 1.0 - prediction.btts_yes


def _totals_candidates(prediction) -> list[tuple[str, float]]:
    """One candidate per over/under LINE `models/live.py` has a number for -- over and under at
    the SAME line are the two outcomes of one market (only the stronger side is a candidate), but
    different lines (1.5 vs. 2.5 vs. 3.5) are genuinely separate markets and each gets its own
    independent shot at clearing the edge threshold."""
    candidates = []
    for line, sides in prediction.over_under.items():
        over_prob, under_prob = sides["over"], sides["under"]
        if over_prob >= under_prob:
            candidates.append((f"over_{line:g}", over_prob))
        else:
            candidates.append((f"under_{line:g}", under_prob))
    return candidates


def _handicap_candidates(prediction) -> list[tuple[str, float]]:
    """One candidate per handicap LINE `models/live.py` has a number for -- the home side of the
    line (-m) and the away side (+m) are the two outcomes of one market (only the stronger side
    is a candidate, same reasoning as `_totals_candidates`); different magnitudes are genuinely
    separate markets."""
    candidates = []
    for line, sides in prediction.handicap.items():
        home_prob, away_prob = sides["home"], sides["away"]
        if home_prob >= away_prob:
            candidates.append((f"home_handicap_{-line:g}", home_prob))
        else:
            candidates.append((f"away_handicap_{line:g}", away_prob))
    return candidates


def _corners_candidates(prediction) -> list[tuple[str, float]]:
    """One candidate per total-corners LINE, same reasoning as `_totals_candidates` -- but only
    when `models/live.py` actually produced a corners prediction (None until enough matches with
    REAL corner counts exist -- see `models/baselines/football_corners.py`'s own docstring, which
    is most of the time right now since that can only ever populate going forward)."""
    if not prediction.corners_over_under:
        return []
    candidates = []
    for line, sides in prediction.corners_over_under.items():
        over_prob, under_prob = sides["over"], sides["under"]
        if over_prob >= under_prob:
            candidates.append((f"corners_over_{line:g}", over_prob))
        else:
            candidates.append((f"corners_under_{line:g}", under_prob))
    return candidates


def _cards_candidates(prediction) -> list[tuple[str, float]]:
    """Same as `_corners_candidates`, for total cards (`models/baselines/football_cards.py`)."""
    if not prediction.cards_over_under:
        return []
    candidates = []
    for line, sides in prediction.cards_over_under.items():
        over_prob, under_prob = sides["over"], sides["under"]
        if over_prob >= under_prob:
            candidates.append((f"cards_over_{line:g}", over_prob))
        else:
            candidates.append((f"cards_under_{line:g}", under_prob))
    return candidates


def _candidate_markets(prediction) -> list[tuple[str, float]]:
    """Every market this job is willing to check a real price for this tick -- one candidate per
    independent market, never both sides of the same one (see module docstring and each helper
    above)."""
    return [
        _h2h_candidate(prediction), _btts_candidate(prediction),
        *_totals_candidates(prediction), *_handicap_candidates(prediction),
        *_corners_candidates(prediction), *_cards_candidates(prediction),
    ]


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


def _already_priced(db: Session, sport: str, event_id: str, market: str) -> bool:
    return (
        db.query(Pick.id)
        .filter(Pick.sport == sport, Pick.event_id == event_id, Pick.market == market)
        .first() is not None
    )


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

    poisson_champion = registry.get_champion(db, sport, "poisson_elo_form", competition_code)

    created: list[Pick] = []
    for fixture in _upcoming_fixtures(db, sport, competition_code, lead_window_hours):
        prediction = predict_live_match(db, competition_code, fixture.home_name, fixture.away_name)
        if prediction is None:
            continue

        for market, model_prob in _candidate_markets(prediction):
            if _already_priced(db, sport, fixture.source_event_id, market):
                continue

            edge_result = check_edge(
                db, sport, fixture.home_name, fixture.away_name, fixture.kickoff_utc, market, model_prob,
            )
            if edge_result is None or edge_result.edge < min_edge:
                continue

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
