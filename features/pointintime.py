"""The one place that loads match history for feature-building and backtesting. Every caller --
baselines, the walk-forward backtester, eventually the deep models -- goes through
`load_finished_matches()` rather than querying `Fixture`/`Result` directly, so the leakage guard
(the `as_of` cutoff) lives in exactly one place instead of being re-implemented, and potentially
gotten wrong, in every model module.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from db.models import Fixture, Result


@dataclass(frozen=True)
class MatchRecord:
    """A finished match, decoupled from any particular data source's JSON shape -- this is what
    features/models actually consume, not raw football-data.org or API-Football payloads."""

    date: datetime
    home: str
    away: str
    home_goals: int
    away_goals: int


def load_finished_matches(
    db: Session, competition_code: str, as_of: datetime | None = None,
) -> list[MatchRecord]:
    """Every finished match in `competition_code` with kickoff strictly before `as_of`
    (defaults to now), sorted oldest-first. This is the leakage guard: a match is in this list
    only if it had already been played at the point in time being asked about."""
    cutoff = as_of or datetime.now(timezone.utc)
    rows = (
        db.query(Fixture, Result)
        .join(Result, Result.fixture_id == Fixture.id)
        .filter(
            Fixture.competition_code == competition_code,
            Fixture.kickoff_utc < cutoff,
        )
        .order_by(Fixture.kickoff_utc.asc())
        .all()
    )
    return [
        MatchRecord(
            date=fixture.kickoff_utc, home=fixture.home_name, away=fixture.away_name,
            home_goals=result.home_score, away_goals=result.away_score,
        )
        for fixture, result in rows
    ]


def rest_days_before(matches: list[MatchRecord], team: str, as_of: datetime) -> float | None:
    """Days since `team`'s most recent match strictly before `as_of`, from the same point-in-time
    `matches` list the caller already loaded -- None if the team has no prior match in it (e.g.
    newly promoted, or too early in the ingested history to know)."""
    prior = [m.date for m in matches if as_of > m.date and (m.home == team or m.away == team)]
    if not prior:
        return None
    return (as_of - max(prior)).total_seconds() / 86400.0
