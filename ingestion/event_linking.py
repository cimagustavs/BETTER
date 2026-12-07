"""Links a Fixture (football-data.org identity: numeric source_event_id) to the Odds-API
`event_id` its h2h odds were stored under in `odds_history` -- the two sources use entirely
different id spaces, and `odds_history` never stored team names directly, only the outcome labels
The Odds API itself used ("Draw" plus each team's own name as it spells it). Matching is name-
normalization + alias, the same discipline team-name matching uses anywhere else in this project
-- a name that doesn't resolve is reported (None), never guessed.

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


def h2h_outcome_name(market: str, home_name: str, away_name: str) -> str | None:
    """The odds_history outcome label for a 1X2 pick market -- None for any other market, since
    `ingestion/odds_api.py` only ever ingests the "h2h" market (see its own docstring). Shared by
    scheduler/settlement.py (closing price) and models/ev.py (current best price) so the two never
    drift apart on what "home_win" etc. means in odds_history's own vocabulary."""
    return {"home_win": home_name, "draw": "Draw", "away_win": away_name}.get(market)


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
