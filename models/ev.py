"""Phase 5's "EV check" box: model probability vs. the market's own implied probability, read
from `odds_history` -- the only place real bookmaker prices live. `ingestion/odds_api.py` ingests
h2h, totals, btts, and spreads/Asian handicap (totals/btts added 2026-12-08 per your "every single
bet analysed" request; spreads added the same day per your "go further with all the bets it
analyses" request) -- a pick on any OTHER market still has no real price to compare against and
can't be posted from this check alone; see `ingestion/event_linking.odds_market_key`'s own
docstring for exactly which markets that covers.

Shopping for the best price: a subscriber-facing pick should point at whichever bookmaker
currently offers the best (highest) price for that outcome, not an arbitrary one -- but the
bookmaker chosen here becomes `Pick.book_name`, which `scheduler/settlement.py`'s closing-price
lookup later filters on. Posting at book X's price and then checking book Y's closing line would
silently invalidate CLV, so the two must always agree on "which book."
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from db.models import OddsHistory
from ingestion.event_linking import find_event_id, odds_market_key, outcome_name


def implied_prob(decimal_odds: float) -> float:
    return 1.0 / decimal_odds


@dataclass(frozen=True)
class MarketPrice:
    price: float
    bookmaker: str


def best_price(
    db: Session, sport: str, home_name: str, away_name: str, kickoff_utc: datetime, market: str,
) -> MarketPrice | None:
    """The best (highest) currently-known price for this pick's outcome, across every bookmaker
    that's posted one -- None if the market isn't one odds_history tracks, the fixture hasn't been
    linked to an odds_history event yet, or no price has been observed at all."""
    market_key = odds_market_key(market)
    resolved_outcome = outcome_name(market, home_name, away_name)
    if market_key is None or resolved_outcome is None:
        return None

    event_id = find_event_id(db, sport, home_name, away_name, kickoff_utc)
    if event_id is None:
        return None

    rows = (
        db.query(OddsHistory)
        .filter(
            OddsHistory.event_id == event_id, OddsHistory.market == market_key,
            OddsHistory.outcome == resolved_outcome,
        )
        .all()
    )
    if not rows:
        return None

    latest_by_book: dict[str, OddsHistory] = {}
    for row in rows:
        prev = latest_by_book.get(row.bookmaker)
        if prev is None or row.observed_at > prev.observed_at:
            latest_by_book[row.bookmaker] = row

    best = max(latest_by_book.values(), key=lambda r: r.price)
    return MarketPrice(price=best.price, bookmaker=best.bookmaker)


@dataclass(frozen=True)
class EdgeResult:
    market: str
    model_prob: float
    book_price: float
    book_name: str
    edge: float  # model_prob - implied_prob(book_price); positive means the model likes it more than the market does


def check_edge(
    db: Session, sport: str, home_name: str, away_name: str, kickoff_utc: datetime,
    market: str, model_prob: float,
) -> EdgeResult | None:
    """None when there's no real price to check against (see `best_price`) -- the caller must
    treat that as "can't evaluate this pick yet," never as zero edge."""
    price = best_price(db, sport, home_name, away_name, kickoff_utc, market)
    if price is None:
        return None
    edge = model_prob - implied_prob(price.price)
    return EdgeResult(
        market=market, model_prob=model_prob, book_price=price.price,
        book_name=price.bookmaker, edge=edge,
    )
