"""football-data.org ingestion -- ported from soccer_model.py's fd_get / get_finished_matches /
get_scheduled_matches / get_match_result.

Free tier: ~10 req/min, scores are delayed, no player data (that's api_football.py's job --
football-data.org's free tier doesn't expose lineups/injuries). This module owns fixtures and
results; settlement is on regular time (90'), stripping extra-time/penalties for knockout
matches, same as the original code, because betting markets settle on the 90-minute score.
"""
import os
from datetime import datetime

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from db.models import Fixture, Result
from ingestion.base import IngestionSource, RateLimitedSession, cached_get_json

FD_API_KEY = os.environ.get("FOOTBALL_DATA_API_KEY") or os.environ.get("FD_API_KEY", "")
FD_BASE = "https://api.football-data.org/v4"

COMPETITIONS = {
    "PL": "Premier League",
    "PD": "La Liga",
    "SA": "Serie A",
    "BL1": "Bundesliga",
    "FL1": "Ligue 1",
    "CL": "Champions League",
    "WC": "World Cup",
    "EC": "European Championship",
}
NATIONAL_TEAM_COMPETITIONS = {"WC", "EC"}


class FootballDataSource(IngestionSource):
    name = "football_data"
    sport = "football"

    def __init__(self, session: RateLimitedSession | None = None):
        # Free tier is ~10 req/min -- 6s between calls to the same host stays well clear of it.
        self.http = session or RateLimitedSession(min_interval_seconds=6.0)

    def _get(self, path: str, params: dict, ttl_seconds: int) -> dict:
        url = f"{FD_BASE}{path}"
        headers = {"X-Auth-Token": FD_API_KEY}
        return cached_get_json(self.http, url, params=params, headers=headers, ttl_seconds=ttl_seconds)

    def fetch(self, ttl_seconds: int = 300, **kwargs) -> dict:
        out = {}
        for code in COMPETITIONS:
            scheduled = self._get(f"/competitions/{code}/matches", {"status": "SCHEDULED"}, ttl_seconds)
            finished = self._get(f"/competitions/{code}/matches", {"status": "FINISHED"}, ttl_seconds)
            out[code] = {"scheduled": scheduled, "finished": finished}
        return out

    def validate(self, raw: dict) -> bool:
        return any(
            (isinstance(v.get("scheduled"), dict) and v["scheduled"].get("matches"))
            or (isinstance(v.get("finished"), dict) and v["finished"].get("matches"))
            for v in raw.values()
        )

    def store(self, db: Session, raw: dict, **kwargs) -> int:
        rows = 0
        for code, payload in raw.items():
            name = COMPETITIONS[code]
            for status_key, matches_payload in payload.items():
                if not isinstance(matches_payload, dict):
                    continue  # error dict from cached_get_json (403 on a paid-tier competition, etc.)
                matches = matches_payload.get("matches") or []
                if not matches:
                    continue
                self.save_raw_snapshot(
                    db, endpoint=f"/competitions/{code}/matches",
                    params={"status": status_key.upper()}, payload=matches,
                )
                for m in matches:
                    rows += self._upsert_match(db, code, name, m)
        return rows

    def _upsert_match(self, db: Session, code: str, name: str, m: dict) -> int:
        match_id = m.get("id")
        home = (m.get("homeTeam") or {}).get("name")
        away = (m.get("awayTeam") or {}).get("name")
        kickoff = m.get("utcDate")
        if match_id is None or not (home and away and kickoff):
            return 0
        status = m.get("status", "SCHEDULED")
        kickoff_dt = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))

        stmt = pg_insert(Fixture).values(
            sport="football", source=self.name, source_event_id=str(match_id),
            competition_code=code, competition_name=name,
            home_name=home, away_name=away, kickoff_utc=kickoff_dt, status=status,
            neutral_venue=code in NATIONAL_TEAM_COMPETITIONS,
        ).on_conflict_do_update(
            index_elements=["source", "source_event_id"],
            set_={"status": status, "kickoff_utc": kickoff_dt},
        )
        db.execute(stmt)
        written = 1

        if status == "FINISHED":
            written += self._upsert_result(db, match_id, m.get("score", {}))
        return written

    def _upsert_result(self, db: Session, match_id, score: dict) -> int:
        # fullTime includes extra time / penalties for knockout games; betting markets settle on
        # the 90-minute score, so prefer regularTime when the match went past 90'.
        if score.get("duration") in ("EXTRA_TIME", "PENALTY_SHOOTOUT") and score.get("regularTime"):
            rt = score["regularTime"]
            hg, ag = rt.get("home"), rt.get("away")
            regular_time = True
        else:
            ft = score.get("fullTime", {})
            hg, ag = ft.get("home"), ft.get("away")
            regular_time = score.get("duration") not in ("EXTRA_TIME", "PENALTY_SHOOTOUT")

        if hg is None or ag is None:
            return 0

        fixture_row = db.query(Fixture).filter_by(source=self.name, source_event_id=str(match_id)).one_or_none()
        if fixture_row is None:
            return 0

        stmt = pg_insert(Result).values(
            fixture_id=fixture_row.id, home_score=hg, away_score=ag, settled_on_regular_time=regular_time,
        ).on_conflict_do_update(
            index_elements=["fixture_id"],
            set_={"home_score": hg, "away_score": ag, "settled_on_regular_time": regular_time},
        )
        db.execute(stmt)
        return 1


def football_data_source() -> FootballDataSource:
    return FootballDataSource()
