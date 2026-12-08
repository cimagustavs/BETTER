"""The Odds API ingestion -- ported from signal_bot.py's fetch_odds().

The old code fetched, used, and discarded odds on every 30-min scan -- no history, so there was
no way to compute closing-line value later. This version appends every observed price to
odds_history with a timestamp, which is the whole CLV backbone the self-learning loop needs.

Region is `eu` (sharp/market-average consensus), not `us` like the original -- per PLAN.md,
LVBet turned out to have no developer API and isn't in The Odds API's bookmaker list under any
region, so there's no single "main book" dependency; the EV pathway compares the model's
probability against this market consensus instead.

Markets requested (bulk, `OddsApiSource`): `h2h`, `totals`, `btts`, `spreads` (totals/btts added
2026-12-08 per your "every single bet analysed" request; spreads added the same day per your "go
further with all the bets it analyses" request -- `models/live.py` already computes real
over/under, BTTS, and Asian handicap probabilities, but had nothing real to check handicap
against until now). `(unverified)`: the exact "totals"/"btts"/"spreads" market key names and
their tier availability are per The Odds API's documented market list, not confirmed against a
live response in this session. `store()` only ever persists market keys it recognizes (see
`KNOWN_MARKET_KEYS`) -- a key the account isn't entitled to, or that The Odds API renames,
degrades to "no extra rows for that market," never a crash. A totals line is stored as
"Over 2.5"/"Under 2.5" (outcome name + the market's own "point" field); a spreads line as the
team's own name plus its SIGNED point, e.g. "Arsenal -1.5" (the explicit `:+g` sign is what lets
the home/away side of the SAME magnitude round-trip to two different outcome strings, unlike
totals where the side is already in the outcome's own "name"). Both match
`ingestion/event_linking.outcome_name`'s own formatting exactly, so the two sides never drift
apart.

**Corners/cards (`OddsApiEventMarketsSource`, added 2026-12-08) are a SEPARATE fetch, not an
addition to the bulk MARKETS string above -- correcting a same-day mistake.** An earlier check of
the-odds-api.com's own docs this session (feeding `models/baselines/football_corners.py`'s
original "no real price" note) actually failed with a DNS error, because that host hadn't been
added to this session's network allowlist yet, and got misread as "The Odds API has no corners
market" rather than "couldn't check." A fresh fetch, once the host resolved, shows the docs list
`alternate_totals_corners` and `alternate_totals_cards` under "Other soccer betting markets" --
but the SAME page calls these "Additional Markets," which it explicitly says are NOT in the bulk
`/sports/{sport}/odds` response at all and must be fetched one event at a time via
`/sports/{sport}/events/{eventId}/odds`. That's a real per-event API call, not the one call per
sport_key every other market rides on, so `OddsApiEventMarketsSource` is only ever run for
fixtures already inside the picks lead window (`scheduler/jobs.py` resolves which, right after
the bulk fetch populates the h2h rows `ingestion/event_linking.find_event_id` needs to resolve an
odds-api event id) -- never for every tracked fixture on every tick. `(unverified)`: whether
`eu`-region bookmakers (as opposed to the US ones the same docs page calls out for some other
niche soccer markets) actually carry corners/cards for these competitions at all is not confirmed
against a live response in this session -- a fixture with no bookmaker offering either market
simply gets no OddsHistory rows for it, same fail-soft behavior as any other thin market, never a
crash or a fabricated price.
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

# Matches FOOTBALL_SPORT_KEYS above, 1:1, to football-data.org's own competition codes (the ones
# .env.example documents for COMP_*_WEBHOOK: PL, PD, SA, BL1, FL1, CL, WC) -- needed to build an
# /events/{eventId}/odds URL, which is keyed by sport_key, from a Fixture, which only knows its
# competition_code. Only "PL" is actually exercised today: scheduler/picks.py's own
# PRIMARY_COMPETITION_CODE scopes real pick generation to the Premier League alone.
SPORT_KEY_BY_COMPETITION_CODE = {
    "PL": "soccer_epl",
    "PD": "soccer_spain_la_liga",
    "SA": "soccer_italy_serie_a",
    "BL1": "soccer_germany_bundesliga",
    "FL1": "soccer_france_ligue_one",
    "CL": "soccer_uefa_champs_league",
    "WC": "soccer_fifa_world_cup",
}

REGION = "eu"
MARKETS = "h2h,totals,btts,spreads"
KNOWN_MARKET_KEYS = {"h2h", "totals", "btts", "spreads"}

# The two corners/cards markets models/live.py actually has a model number for (total over/under
# only) -- The Odds API's "Other soccer betting markets" table also lists corners_1x2,
# alternate_spreads_corners/cards, and alternate_team_totals_corners, which could price a richer
# set of candidates later, but there's no model output for any of those yet, so fetching them now
# would just be unused quota spend.
EXTRA_MARKETS = "alternate_totals_corners,alternate_totals_cards"
EXTRA_MARKET_KEYS = {"alternate_totals_corners", "alternate_totals_cards"}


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


class OddsApiEventMarketsSource(IngestionSource):
    """Corners/cards totals -- see the module docstring's "Corners/cards" section for why this is
    a separate per-event fetch rather than an addition to `OddsApiSource`'s bulk MARKETS string.

    Takes its event list from the CALLER (`event_refs`, a list of `(sport_key, odds_api_event_id)`
    pairs) rather than querying fixtures itself -- `fetch()`/`store()` only ever see what
    `scheduler/jobs.py` already resolved to be inside the picks lead window, keeping this class
    itself free of any opinion about which fixtures matter (same separation of concerns as every
    other `IngestionSource`: it only knows how to talk to the API)."""
    name = "odds_api_event_markets"
    sport = "football"  # corners/cards are soccer-specific; no UFC equivalent requested

    def __init__(self, session: RateLimitedSession | None = None):
        self.http = session or RateLimitedSession(min_interval_seconds=1.0)

    def fetch(self, event_refs: list[tuple[str, str]] = (), ttl_seconds: int = 300, **kwargs) -> dict:
        results = {}
        for sport_key, event_id in event_refs:
            url = f"{BASE_URL}/{sport_key}/events/{event_id}/odds"
            params = {"apiKey": ODDS_API_KEY, "regions": REGION, "markets": EXTRA_MARKETS, "oddsFormat": "decimal"}
            results[event_id] = cached_get_json(self.http, url, params=params, ttl_seconds=ttl_seconds)
        return results

    def validate(self, raw: dict) -> bool:
        return any(isinstance(v, dict) and "bookmakers" in v for v in raw.values())

    def store(self, db: Session, raw: dict, **kwargs) -> int:
        rows = 0
        now = datetime.now(timezone.utc)
        for event_id, event in raw.items():
            if not isinstance(event, dict) or "bookmakers" not in event:
                continue  # error dict from cached_get_json (bad key, no coverage for this event, etc.)

            self.save_raw_snapshot(
                db, endpoint=f"/events/{event_id}/odds",
                params={"regions": REGION, "markets": EXTRA_MARKETS}, payload=event,
            )

            for bookmaker in event.get("bookmakers", []):
                book_name = bookmaker.get("key") or bookmaker.get("title", "unknown")
                for market in bookmaker.get("markets", []):
                    market_key = market.get("key")
                    if market_key not in EXTRA_MARKET_KEYS:
                        continue  # not one of ours, or not on this plan -- never a crash
                    for outcome in market.get("outcomes", []):
                        price = outcome.get("price")
                        point = outcome.get("point")
                        if price is None or point is None:
                            continue  # an outcome with no line isn't gradeable
                        # Same "Over 9.5"/"Under 9.5" convention as OddsApiSource's totals
                        # handling above -- safe to reuse even though these rows live under a
                        # different `market` key, since models/ev.py/settlement.py always look
                        # up by (event_id, market, outcome) together, never outcome alone.
                        outcome_name = f"{outcome.get('name', '')} {point:g}"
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


def event_markets_source() -> OddsApiEventMarketsSource:
    return OddsApiEventMarketsSource()
