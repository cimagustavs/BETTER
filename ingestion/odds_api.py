"""The Odds API ingestion -- ported from signal_bot.py's fetch_odds().

The old code fetched, used, and discarded odds on every 30-min scan -- no history, so there was
no way to compute closing-line value later. This version appends every observed price to
odds_history with a timestamp, which is the whole CLV backbone the self-learning loop needs.

Region is `eu` (sharp/market-average consensus), not `us` like the original -- per PLAN.md,
LVBet turned out to have no developer API and isn't in The Odds API's bookmaker list under any
region, so there's no single "main book" dependency; the EV pathway compares the model's
probability against this market consensus instead.

Markets requested: `h2h`, `totals`, `btts`, `spreads` (totals/btts added 2026-12-08 per your "every
single bet analysed" request; spreads added the same day per your "go further with all the bets it
analyses" request -- `models/live.py` already computes real over/under, BTTS, and Asian handicap
probabilities, but had nothing real to check handicap against until now). `(unverified)`: the
exact "totals"/"btts"/"spreads" market key names and their tier availability are per The Odds
API's documented market list, not confirmed against a live response in this session. `store()`
only ever persists market keys it recognizes (see `KNOWN_MARKET_KEYS`) -- a key the account isn't
entitled to, or that The Odds API renames, degrades to "no extra rows for that market," never a
crash. A totals line is stored as "Over 2.5"/"Under 2.5" (outcome name + the market's own "point"
field); a spreads line as the team's own name plus its SIGNED point, e.g. "Arsenal -1.5" (the
explicit `:+g` sign is what lets the home/away side of the SAME magnitude round-trip to two
different outcome strings, unlike totals where the side is already in the outcome's own "name").
Both match `ingestion/event_linking.outcome_name`'s own formatting exactly, so the two sides never
drift apart.
"""
import os
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from db.models import OddsHistory
from ingestion.base import IngestionSource, RateLimitedSession, cached_get_json

ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "")
BASE_URL = "https://api.the-odds-api.com/v4/sports"

FOOTBALL_SPORT_KEYS = [
    "soccer_epl",
    "soccer_spain_la_liga",
    "soccer_italy_serie_a",
    "soccer_germany_bundesliga",
    "soccer_france_ligue_one",
    "soccer_uefa_champs_league",
    "soccer_fifa_world_cup",
]
UFC_SPORT_KEY = "mma_mixed_martial_arts"

REGION = "eu"
MARKETS = "h2h,totals,btts,spreads"
KNOWN_MARKET_KEYS = {"h2h", "totals", "btts", "spreads"}


class OddsApiSource(IngestionSource):
    name = "odds_api"

    def __init__(self, sport: str, sport_keys: list[str], session: RateLimitedSession | None = None):
        self.sport = sport
        self.sport_keys = sport_keys
        self.http = session or RateLimitedSession(min_interval_seconds=1.0)

    def fetch(self, ttl_seconds: int = 300, **kwargs) -> dict:
        events_by_key = {}
        for key in self.sport_keys:
            url = f"{BASE_URL}/{key}/odds"
            params = {"apiKey": ODDS_API_KEY, "regions": REGION, "markets": MARKETS, "oddsFormat": "decimal"}
            events_by_key[key] = cached_get_json(self.http, url, params=params, ttl_seconds=ttl_seconds)
        return events_by_key

    def validate(self, raw: dict) -> bool:
        return any(isinstance(v, list) and v for v in raw.values())

    def store(self, db: Session, raw: dict, **kwargs) -> int:
        rows = 0
        now = datetime.now(timezone.utc)
        for sport_key, events in raw.items():
            if not isinstance(events, list):
                continue  # error dict from cached_get_json (bad key, rate limited, etc.)

            self.save_raw_snapshot(
                db, endpoint=f"/sports/{sport_key}/odds",
                params={"regions": REGION, "markets": MARKETS}, payload=events,
            )

            for event in events:
                event_id = event.get("id")
                if not event_id:
                    continue
                for bookmaker in event.get("bookmakers", []):
                    book_name = bookmaker.get("key") or bookmaker.get("title", "unknown")
                    for market in bookmaker.get("markets", []):
                        market_key = market.get("key")
                        if market_key not in KNOWN_MARKET_KEYS:
                            continue  # not one of ours, or not on this plan -- never a crash
                        for outcome in market.get("outcomes", []):
                            price = outcome.get("price")
                            if price is None:
                                continue
                            outcome_name = outcome.get("name", "")
                            if market_key == "totals":
                                point = outcome.get("point")
                                if point is None:
                                    continue  # a totals outcome with no line isn't gradeable
                                outcome_name = f"{outcome_name} {point:g}"
                            elif market_key == "spreads":
                                point = outcome.get("point")
                                if point is None:
                                    continue  # a spreads outcome with no line isn't gradeable
                                outcome_name = f"{outcome_name} {point:+g}"
                            db.add(OddsHistory(
                                sport=self.sport,
                                event_id=event_id,
                                bookmaker=book_name,
                                market=market_key,
                                outcome=outcome_name,
                                price=price,
                                observed_at=now,
                            ))
                            rows += 1
        return rows


def football_source() -> OddsApiSource:
    return OddsApiSource(sport="football", sport_keys=FOOTBALL_SPORT_KEYS)


def ufc_source() -> OddsApiSource:
    return OddsApiSource(sport="ufc", sport_keys=[UFC_SPORT_KEY])
