"""Links a Fixture (football-data.org identity: numeric source_event_id) to the Odds-API
`event_id` its h2h odds were stored under in `odds_history` -- the two sources use entirely
different id spaces, and `odds_history` never stored team names directly, only the outcome labels
The Odds API itself used ("Draw" plus each team's own name as it spells it). Matching is name-
normalization + alias, the same discipline team-name matching uses anywhere else in this project
-- a name that doesn't resolve is reported (None), never guessed.

Linking itself (`find_event_id`) only ever looks at "h2h" rows: it's the one market whose
outcomes carry team names at all, so it's the only one that can identify WHICH odds-api event a
fixture matches. Once an event_id is known, `outcome_name`/`odds_market_key` below resolve a
specific Pick market (including totals/btts, added 2026-12-08 per your "every single bet
analysed" request; Asian handicap/spreads, added the same day per your "go further with all
the bets it analyses" request; and total corners/total cards, same day, once
`ingestion/odds_api.OddsApiEventMarketsSource` gave them a real price to resolve against) to the
right odds_history row -- shared by `models/ev.py` (current best price) and
`scheduler/settlement.py` (closing price) so the two never drift apart on vocabulary.

This exists for Phase 4's settlement/CLV capture (scheduler/settlement.py): a Pick is created
against a Fixture, but its closing price lives in odds_history keyed by the Odds-API's own id.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from db.models import OddsHistory

ALIASES: dict[str, str] = {
    "man united": "manchester united",
    "man utd": "manchester united",
    "man city": "manchester city",
    "nott'm forest": "nottingham forest",
    "spurs": "tottenham hotspur",
    "tottenham": "tottenham hotspur",
    "newcastle": "newcastle united",
    "west ham": "west ham united",
    "brighton": "brighton & hove albion",
    "wolves": "wolverhampton wanderers",
}
_STRIP_WORDS = {"fc", "afc"}
DEFAULT_TOLERANCE = timedelta(days=2)


def _normalize(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9& ]", "", name.lower()).strip()
    words = [w for w in cleaned.split() if w not in _STRIP_WORDS]
    return " ".join(words)


def _resolve(name: str, normalized_candidates: dict[str, str]) -> str | None:
    norm = _normalize(name)
    if norm in normalized_candidates:
        return normalized_candidates[norm]
    aliased = ALIASES.get(norm)
    if aliased and aliased in normalized_candidates:
        return normalized_candidates[aliased]
    return None


def odds_market_key(pick_market: str) -> str | None:
    """Which `OddsHistory.market` group a Pick's specific market lives under -- "h2h" for the
    three 1X2 outcomes, "totals" for any over/under line, "btts" for both-teams-to-score, "spreads"
    (added 2026-12-08, per your "go further with all the bets it analyses" request) for an Asian
    handicap line, home or away side, and (same day) "alternate_totals_corners"/
    "alternate_totals_cards" for a total-corners/total-cards line --
    `ingestion/odds_api.OddsApiEventMarketsSource`'s own market keys, used as-is rather than
    renamed, since there's no ambiguity to resolve the way "totals" (goals) already covers the
    generic over/under group name. `(unverified)`: "spreads" and the two "alternate_totals_*" keys
    are The Odds API's own documented market keys, not confirmed against a live response in this
    session. None for a market odds_history still has no concept of at all."""
    if pick_market in ("home_win", "draw", "away_win"):
        return "h2h"
    if pick_market in ("btts_yes", "btts_no"):
        return "btts"
    if pick_market.startswith("over_") or pick_market.startswith("under_"):
        return "totals"
    if pick_market.startswith("home_handicap_") or pick_market.startswith("away_handicap_"):
        return "spreads"
    if pick_market.startswith("corners_over_") or pick_market.startswith("corners_under_"):
        return "alternate_totals_corners"
    if pick_market.startswith("cards_over_") or pick_market.startswith("cards_under_"):
        return "alternate_totals_cards"
    return None


def outcome_name(pick_market: str, home_name: str, away_name: str) -> str | None:
    """The odds_history outcome label for a Pick's specific market -- None for a market
    odds_history has no concept of at all (see `odds_market_key`). Shared by
    scheduler/settlement.py (closing price) and models/ev.py (current best price) so the two never
    drift apart on vocabulary.

    "totals" lines are stored as "Over 2.5"/"Under 2.5" (`ingestion/odds_api.py` builds this from
    The Odds API's own "name" + "point" fields, same `:g` formatting used here so "over_2.5"'s line
    round-trips to the exact string stored); "btts" as plain "Yes"/"No"; "spreads" as the team's
    own name plus its SIGNED line, e.g. "Arsenal -0.5"/"Chelsea +0.5" (`:+g` so the home/away split
    at the same magnitude never collides -- see `ingestion/odds_api.py` for the matching ingest
    side); corners/cards (added 2026-12-08, `_over_under_outcome` below) the exact same
    "Over 9.5"/"Under 9.5" shape as "totals", just under their own market keys."""
    h2h = {"home_win": home_name, "draw": "Draw", "away_win": away_name}
    if pick_market in h2h:
        return h2h[pick_market]
    if pick_market == "btts_yes":
        return "Yes"
    if pick_market == "btts_no":
        return "No"
    if pick_market.startswith("over_") or pick_market.startswith("under_"):
        side, _, line = pick_market.partition("_")
        try:
            line_value = float(line)
        except ValueError:
            return None
        return f"{side.capitalize()} {line_value:g}"
    if pick_market.startswith("home_handicap_") or pick_market.startswith("away_handicap_"):
        side, team = ("home_handicap_", home_name) if pick_market.startswith("home_handicap_") else ("away_handicap_", away_name)
        try:
            line_value = float(pick_market[len(side):])
        except ValueError:
            return None
        return f"{team} {line_value:+g}"
    if pick_market.startswith("corners_over_") or pick_market.startswith("corners_under_"):
        return _over_under_outcome(pick_market, "corners_over_", "corners_under_")
    if pick_market.startswith("cards_over_") or pick_market.startswith("cards_under_"):
        return _over_under_outcome(pick_market, "cards_over_", "cards_under_")
    return None


def _over_under_outcome(pick_market: str, over_prefix: str, under_prefix: str) -> str | None:
    """Shared by corners/cards (added 2026-12-08) -- same "Over 9.5"/"Under 9.5" string shape as
    the goals "totals" case above, just with a market-specific prefix to strip instead of the
    generic "over_"/"under_" (corners/cards live under their OWN `OddsHistory.market` keys --
    see `odds_market_key` -- so there's no collision risk in reusing the exact same outcome text)."""
    is_over = pick_market.startswith(over_prefix)
    line = pick_market[len(over_prefix):] if is_over else pick_market[len(under_prefix):]
    try:
        line_value = float(line)
    except ValueError:
        return None
    return f"{'Over' if is_over else 'Under'} {line_value:g}"


def find_event_id(
    db: Session, sport: str, home_name: str, away_name: str, kickoff_utc: datetime,
    tolerance: timedelta = DEFAULT_TOLERANCE,
) -> str | None:
    """Finds the `odds_history` event_id whose "h2h" outcomes include both `home_name` and
    `away_name` (name-resolved), observed within `tolerance` of `kickoff_utc` -- or None if no
    stored event matches, which the caller must treat as "no odds captured for this fixture," not
    an error. The time window matters: the same two teams can meet more than once in a season, so
    matching on team names alone could silently resolve to the wrong fixture's odds."""
    rows = (
        db.query(OddsHistory.event_id, OddsHistory.outcome, OddsHistory.observed_at)
        .filter(
            OddsHistory.sport == sport, OddsHistory.market == "h2h",
            OddsHistory.observed_at >= kickoff_utc - tolerance,
            OddsHistory.observed_at <= kickoff_utc + tolerance,
        )
        .all()
    )

    outcomes_by_event: dict[str, set[str]] = {}
    last_seen: dict[str, datetime] = {}
    for event_id, outcome, observed_at in rows:
        if outcome != "Draw":
            outcomes_by_event.setdefault(event_id, set()).add(outcome)
        last_seen[event_id] = max(last_seen.get(event_id, observed_at), observed_at)

    candidates = []
    for event_id, outcomes in outcomes_by_event.items():
        normalized_candidates = {_normalize(o): o for o in outcomes}
        home_match = _resolve(home_name, normalized_candidates)
        away_match = _resolve(away_name, normalized_candidates)
        if home_match and away_match and home_match != away_match:
            candidates.append(event_id)

    if not candidates:
        return None
    # More than one event matches the team pair within the window (a reverse fixture elsewhere
    # in a wide tolerance window, say) -- prefer whichever was observed closest to this kickoff.
    return min(candidates, key=lambda e: abs((last_seen[e] - kickoff_utc).total_seconds()))
