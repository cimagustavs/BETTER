"""Phase 4's "Settlement" box: result + closing odds + CLV. For every Pick whose fixture has
finished and that hasn't been settled yet, determines hit/miss, computes profit at the price the
pick was actually posted at (flat-stake units -- Kelly sizing is a separate, later concern; this
just grades the pick itself), and resolves CLV (closing price minus the price taken, in implied-
probability terms, per `Settlement.clv`'s own docstring in db/models.py) from `odds_history` where
a closing price was actually captured.

`Pick.market` is expected to name the SPECIFIC bettable outcome ("home_win", "draw", "away_win",
"btts_yes", "btts_no", "over_2.5", "under_2.5", ...), not a market group -- consistent with
`Pick`'s own uniqueness constraint being (sport, event_id, market). `Pick.event_id` is expected to
be the Fixture's own `source_event_id` (the id space `Fixture`/`Result`/`features.pointintime` use
throughout), not The Odds API's event id -- `ingestion/event_linking.py` bridges the two only when
resolving a closing price.

`ingestion/odds_api.py` ingests h2h, totals, btts, spreads/Asian handicap, and (same day,
`OddsApiEventMarketsSource`) total corners/total cards -- CLV is computed for picks on any of
those six groups. A pick on a market odds_history still has no concept of at all (whole-number/
quarter handicap lines, say -- see `ingestion/event_linking.odds_market_key`) still gets hit/miss
+ profit_units settled (the pick's own `book_price` is enough for that), just with
`closing_price`/`clv` left None, exactly as `Settlement.clv`'s own docstring says: "None if no
closing line captured."

Corners/cards picks have a SECOND, independent way to come up ungradeable beyond "odds_history
has no concept of this market": `result.home_corners`/`away_corners`/`home_cards`/`away_cards`
can still be None even once the fixture has finished, since `ingestion/api_football.py` only
populates them going forward and isn't guaranteed to have run yet (see `db.models.Result`'s own
docstring) -- `_market_hit` returns None for that case too, which the "unrecognized pick market"
warning below will also fire for. That's an expected, temporary state during this market's
ramp-up, not a bug to chase: the pick is simply retried next settlement tick once the real count
arrives.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from db.models import Fixture, OddsHistory, Pick, Result, Settlement
from ingestion.event_linking import find_event_id, odds_market_key, outcome_name
from logging_setup import get_logger

logger = get_logger(__name__)


def _market_hit(market: str, result: Result) -> bool | None:
    """True/False for a market this settlement logic knows how to grade; None for one it doesn't
    recognize, OR (corners/cards) one it recognizes but can't grade yet because the real count
    hasn't arrived (see module docstring) -- either way logged, never silently scored wrong."""
    if market == "home_win":
        return result.home_score > result.away_score
    if market == "draw":
        return result.home_score == result.away_score
    if market == "away_win":
        return result.home_score < result.away_score
    if market == "btts_yes":
        return result.home_score > 0 and result.away_score > 0
    if market == "btts_no":
        return not (result.home_score > 0 and result.away_score > 0)
    if market.startswith("over_") or market.startswith("under_"):
        try:
            threshold = float(market.split("_", 1)[1])
        except ValueError:
            return None
        total = result.home_score + result.away_score
        return total > threshold if market.startswith("over_") else total < threshold
    if market.startswith("home_handicap_") or market.startswith("away_handicap_"):
        # Half-goal lines only (see football_poisson_elo.HANDICAP_LINES) -- the adjusted margin
        # below is never exactly 0 for a half-goal line, so there's no push case to handle here.
        is_home = market.startswith("home_handicap_")
        prefix_len = len("home_handicap_") if is_home else len("away_handicap_")
        try:
            line = float(market[prefix_len:])
        except ValueError:
            return None
        margin = (result.home_score - result.away_score) if is_home else (result.away_score - result.home_score)
        return (margin + line) > 0
    if market.startswith("corners_over_") or market.startswith("corners_under_"):
        if result.home_corners is None or result.away_corners is None:
            return None  # real corner count never arrived for this fixture -- not an unknown market
        try:
            threshold = float(market.split("_", 2)[2])
        except (ValueError, IndexError):
            return None
        total = result.home_corners + result.away_corners
        return total > threshold if market.startswith("corners_over_") else total < threshold
    if market.startswith("cards_over_") or market.startswith("cards_under_"):
        if result.home_cards is None or result.away_cards is None:
            return None  # same gap as corners above
        try:
            threshold = float(market.split("_", 2)[2])
        except (ValueError, IndexError):
            return None
        total = result.home_cards + result.away_cards
        return total > threshold if market.startswith("cards_over_") else total < threshold
    return None


def _closing_price(db: Session, pick: Pick, fixture: Fixture) -> float | None:
    """The same bookmaker's own last-observed price for this pick's specific outcome, at or
    before kickoff -- None if the market isn't one odds_history tracks, the event never got
    linked, or no closing observation was captured (e.g. ingestion started after this fixture's
    odds stopped moving)."""
    market_key = odds_market_key(pick.market)
    resolved_outcome = outcome_name(pick.market, fixture.home_name, fixture.away_name)
    if market_key is None or resolved_outcome is None:
        return None  # not a market odds_history tracks at all (see module docstring)

    event_id = find_event_id(db, pick.sport, fixture.home_name, fixture.away_name, fixture.kickoff_utc)
    if event_id is None:
        return None

    row = (
        db.query(OddsHistory)
        .filter(
            OddsHistory.event_id == event_id, OddsHistory.bookmaker == pick.book_name,
            OddsHistory.market == market_key, OddsHistory.outcome == resolved_outcome,
            OddsHistory.observed_at <= fixture.kickoff_utc,
        )
        .order_by(OddsHistory.observed_at.desc())
        .first()
    )
    return row.price if row else None


def settle_pending_picks(db: Session) -> int:
    """Settles every Pick whose Fixture has finished and that doesn't already have a Settlement.
    Returns the count settled."""
    settled_pick_ids = [row[0] for row in db.query(Settlement.pick_id).all()]
    query = (
        db.query(Pick, Fixture, Result)
        .join(Fixture, Fixture.source_event_id == Pick.event_id)
        .join(Result, Result.fixture_id == Fixture.id)
    )
    if settled_pick_ids:
        query = query.filter(~Pick.id.in_(settled_pick_ids))
    pending = query.all()

    n = 0
    for pick, fixture, result in pending:
        hit = _market_hit(pick.market, result)
        if hit is None:
            logger.warning(
                "unrecognized pick market -- cannot settle",
                extra={"fields": {"pick_id": pick.id, "market": pick.market}},
            )
            continue

        profit_units = (pick.book_price - 1.0) if hit else -1.0
        closing_price = _closing_price(db, pick, fixture)
        clv = None
        if closing_price:
            closing_implied = 1.0 / closing_price
            book_implied = 1.0 / pick.book_price
            clv = closing_implied - book_implied

        db.add(Settlement(
            pick_id=pick.id, hit=hit, closing_price=closing_price, clv=clv,
            profit_units=profit_units, settled_at=datetime.now(timezone.utc),
        ))
        n += 1

    db.commit()
    logger.info("settlement tick complete", extra={"fields": {"settled": n, "pending": len(pending)}})
    return n
