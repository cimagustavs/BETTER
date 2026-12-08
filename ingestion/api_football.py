"""API-Football ingestion -- adds lineups and injury flags that football-data.org's free tier
doesn't expose (see PLAN.md open question #2), plus (added 2026-12-08) each finished fixture's
corner-kick count and total card count, feeding `models/baselines/football_corners.py` and
`models/baselines/football_cards.py` respectively.

This module does NOT create fixtures. football-data.org and API-Football use unrelated fixture
ID spaces, so there's nothing to upsert against until a fixture already exists -- it matches
onto rows football_data.py has already written, by competition + kickoff date (+-6h tolerance
for the two providers disagreeing slightly) + team name. A fixture football_data.py hasn't
ingested yet is silently skipped and picked up on a later scheduler tick.

Lineups/injuries are a pre-match snapshot, not a history: each store() call replaces the
`lineups` rows for a fixture with the latest fetch, since a "doubtful" tag superseded by
"starting" an hour later is the normal case, and PLAN.md's feature list only calls for current
lineup/injury flags, not their history.

Corner kicks and cards are both fetched from the SAME `/fixtures/statistics` response, ONLY for
fixtures this call's own status field reports finished (`FIXTURE_FINISHED_STATUSES`) -- the
endpoint has nothing useful to return before kickoff. `(unverified)`: the exact statistics
response shape ("Corner Kicks"/"Yellow Cards"/"Red Cards" as the stat `type` strings, one block
per team) is per API-Football's publicly documented endpoint, not confirmed against a live
response in this session (see `_store_cards`'s own docstring for how the cards strings were
corroborated instead); a response that doesn't match is simply skipped (0 rows), never a crash.
Written onto the matching `Result` row (created by football_data.py's own result ingestion) -- if
that row doesn't exist yet, this is retried next tick, same pattern as the fixture-matching miss
below. This can only ever populate corner/card data going FORWARD from whenever this call started
running, never retroactively -- see `db.models.Result`'s own docstring.

Rate limits depend on your API-Football plan -- the free "Basic" plan is commonly documented as
10 req/min / 100 req/day; verify against your own dashboard and adjust `min_interval_seconds`
and the scheduler's call frequency (scheduler/jobs.py) accordingly. The daily cap is a scheduling
concern, not something this class enforces.
"""
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import Fixture, Lineup, Result
from ingestion.base import IngestionSource, RateLimitedSession, cached_get_json

API_FOOTBALL_KEY = os.environ.get("API_FOOTBALL_KEY", "")
AF_BASE = "https://v3.football.api-sports.io"

# API-Football numeric league ids, mapped onto football_data.py's own competition codes
# (db/models.py Fixture.competition_code) so rows line up across the two sources.
LEAGUE_IDS = {
    "PL": 39,    # Premier League
    "PD": 140,   # La Liga
    "SA": 135,   # Serie A
    "BL1": 78,   # Bundesliga
    "FL1": 61,   # Ligue 1
    "CL": 2,     # UEFA Champions League
    "WC": 1,     # FIFA World Cup
    "EC": 4,     # UEFA European Championship
}

MATCH_WINDOW = timedelta(hours=6)
FIXTURE_FINISHED_STATUSES = {"FT", "AET", "PEN"}  # API-Football's own short status codes


def _season_for(league_code: str, as_of: datetime) -> int:
    """API-Football's `season` param is the year a season starts. Domestic leagues run roughly
    Aug-May, so Jan-Jun belongs to the season that started the previous calendar year. Tournament
    competitions (WC/EC) just use the calendar year -- the fixtures call returns empty in years
    they aren't held, which is fine, not an error."""
    if league_code in ("WC", "EC"):
        return as_of.year
    return as_of.year if as_of.month >= 7 else as_of.year - 1


class ApiFootballSource(IngestionSource):
    name = "api_football"
    sport = "football"

    def __init__(self, session: RateLimitedSession | None = None):
        self.http = session or RateLimitedSession(min_interval_seconds=6.5)

    def _get(self, path: str, params: dict, ttl_seconds: int) -> dict:
        url = f"{AF_BASE}{path}"
        headers = {"x-apisports-key": API_FOOTBALL_KEY}
        return cached_get_json(self.http, url, params=params, headers=headers, ttl_seconds=ttl_seconds)

    def fetch(self, ttl_seconds: int = 300, **kwargs) -> dict:
        """kwargs: `date` (YYYY-MM-DD, defaults to today UTC) -- fetches that day's fixtures for
        every tracked league, then lineups + injuries for each fixture found. One date at a time
        keeps this aligned with the day football_data.py is covering on the same scheduler tick."""
        date_str = kwargs.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        as_of = datetime.now(timezone.utc)
        out = {}
        for code, league_id in LEAGUE_IDS.items():
            season = _season_for(code, as_of)
            fixtures = self._get(
                "/fixtures", {"league": league_id, "season": season, "date": date_str}, ttl_seconds,
            )
            af_fixtures = fixtures.get("response") if isinstance(fixtures, dict) else None

            lineups_by_id, injuries_by_id, statistics_by_id = {}, {}, {}
            for af_fx in af_fixtures or []:
                af_id = (af_fx.get("fixture") or {}).get("id")
                if af_id is None:
                    continue
                lineups_by_id[af_id] = self._get("/fixtures/lineups", {"fixture": af_id}, ttl_seconds)
                injuries_by_id[af_id] = self._get("/injuries", {"fixture": af_id}, ttl_seconds)

                status = ((af_fx.get("fixture") or {}).get("status") or {}).get("short")
                if status in FIXTURE_FINISHED_STATUSES:
                    statistics_by_id[af_id] = self._get(
                        "/fixtures/statistics", {"fixture": af_id}, ttl_seconds,
                    )

            out[code] = {
                "fixtures": fixtures, "lineups": lineups_by_id, "injuries": injuries_by_id,
                "statistics": statistics_by_id,
            }
        return out

    def validate(self, raw: dict) -> bool:
        return any(
            isinstance(v.get("fixtures"), dict) and v["fixtures"].get("response")
            for v in raw.values()
        )

    def store(self, db: Session, raw: dict, **kwargs) -> int:
        rows = 0
        for code, payload in raw.items():
            fixtures_payload = payload.get("fixtures")
            if not isinstance(fixtures_payload, dict):
                continue  # error dict from cached_get_json (bad key, rate limited, etc.)
            af_fixtures = fixtures_payload.get("response") or []
            if not af_fixtures:
                continue

            self.save_raw_snapshot(
                db, endpoint="/fixtures", params={"league": LEAGUE_IDS[code]}, payload=af_fixtures,
            )
            for af_fx in af_fixtures:
                rows += self._store_one(db, code, af_fx, payload)
        return rows

    def _store_one(self, db: Session, code: str, af_fx: dict, payload: dict) -> int:
        fx = af_fx.get("fixture") or {}
        teams = af_fx.get("teams") or {}
        af_id = fx.get("id")
        home = (teams.get("home") or {}).get("name")
        away = (teams.get("away") or {}).get("name")
        kickoff = fx.get("date")
        if af_id is None or not (home and away and kickoff):
            return 0

        fixture_row = self._match_fixture(db, code, home, away, kickoff)
        if fixture_row is None:
            return 0  # football_data.py hasn't ingested this one yet -- retried next tick

        # Snapshot semantics: this fetch's view of the fixture replaces the last one.
        db.query(Lineup).filter_by(fixture_id=fixture_row.id).delete()

        rows = 0
        lineups_payload = payload.get("lineups", {}).get(af_id)
        if isinstance(lineups_payload, dict):
            rows += self._store_lineups(db, fixture_row.id, lineups_payload.get("response") or [])

        injuries_payload = payload.get("injuries", {}).get(af_id)
        if isinstance(injuries_payload, dict):
            rows += self._store_injuries(db, fixture_row.id, injuries_payload.get("response") or [])

        statistics_payload = payload.get("statistics", {}).get(af_id)
        if isinstance(statistics_payload, dict):
            stats_response = statistics_payload.get("response") or []
            rows += self._store_corners(db, fixture_row.id, teams, stats_response)
            rows += self._store_cards(db, fixture_row.id, teams, stats_response)
        return rows

    def _match_fixture(self, db: Session, code: str, home: str, away: str, kickoff: str) -> Fixture | None:
        """football-data.org and API-Football share no fixture ID, so match on competition +
        kickoff date (+-6h) + team names. Exact-ish names only -- no fuzzy matching -- a miss
        means this fixture's lineups are skipped rather than attached to the wrong match."""
        kickoff_dt = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
        return db.execute(
            select(Fixture).where(
                Fixture.competition_code == code,
                Fixture.kickoff_utc >= kickoff_dt - MATCH_WINDOW,
                Fixture.kickoff_utc <= kickoff_dt + MATCH_WINDOW,
                Fixture.home_name.ilike(home),
                Fixture.away_name.ilike(away),
            )
        ).scalars().first()

    def _store_lineups(self, db: Session, fixture_id: int, lineups: list) -> int:
        rows = 0
        for team_lineup in lineups:
            team_name = (team_lineup.get("team") or {}).get("name", "")
            for group, status in (("startXI", "starting"), ("substitutes", "bench")):
                for entry in team_lineup.get(group) or []:
                    player = entry.get("player") or {}
                    name = player.get("name")
                    if not name:
                        continue
                    db.add(Lineup(
                        fixture_id=fixture_id, team_name=team_name, player_name=name,
                        position=player.get("pos"), status=status,
                    ))
                    rows += 1
        return rows

    def _store_corners(self, db: Session, fixture_id: int, teams: dict, statistics: list) -> int:
        """`statistics`: API-Football's `/fixtures/statistics` response -- one block per team,
        each `{"team": {"id": ..., ...}, "statistics": [{"type": "Corner Kicks", "value": N}, ...]}`.
        Matched to home/away by team id (not list order, which isn't documented as stable).
        None if there's no `Result` row yet (football_data.py hasn't ingested this match's score
        yet), no "Corner Kicks" entry, or its value is null (API-Football returns null for a stat
        it didn't track for this match) -- any of these means 0 rows written, retried next tick,
        never a crash."""
        result = db.query(Result).filter_by(fixture_id=fixture_id).one_or_none()
        if result is None:
            return 0

        home_id = (teams.get("home") or {}).get("id")
        away_id = (teams.get("away") or {}).get("id")
        corners_by_team_id: dict = {}
        for block in statistics:
            team_id = (block.get("team") or {}).get("id")
            for stat in block.get("statistics") or []:
                if stat.get("type") == "Corner Kicks":
                    corners_by_team_id[team_id] = stat.get("value")

        home_corners = corners_by_team_id.get(home_id)
        away_corners = corners_by_team_id.get(away_id)
        if home_corners is None or away_corners is None:
            return 0

        result.home_corners = home_corners
        result.away_corners = away_corners
        return 1

    def _store_cards(self, db: Session, fixture_id: int, teams: dict, statistics: list) -> int:
        """Same shape as `_store_corners`, over the SAME `/fixtures/statistics` blocks (added
        2026-12-08, `models/baselines/football_cards.py`) -- summing "Yellow Cards" + "Red Cards"
        into one total per team, since a "Total Cards" betting market counts every card the same,
        not a weighted "booking points" scheme. `(unverified)`: both stat `type` strings are per
        API-Football's publicly documented endpoint, not confirmed against a live response in
        this session -- the vendor's own docs page is behind a Cloudflare bot-challenge this
        session's fetches can't pass, so this is corroborated instead via two independent
        secondary sources (API-Football's own blog post and a third-party course, both listing
        the same two type strings alongside "Corner Kicks"). Same null discipline as corners:
        either type missing or null for a team means that team's total is unavailable -- skipped
        (0 rows), never assumed zero, even though a true zero-red-cards match is the common case
        and might be the real reason a "Red Cards" entry is missing rather than untracked data."""
        result = db.query(Result).filter_by(fixture_id=fixture_id).one_or_none()
        if result is None:
            return 0

        home_id = (teams.get("home") or {}).get("id")
        away_id = (teams.get("away") or {}).get("id")
        yellow_by_team_id: dict = {}
        red_by_team_id: dict = {}
        for block in statistics:
            team_id = (block.get("team") or {}).get("id")
            for stat in block.get("statistics") or []:
                if stat.get("type") == "Yellow Cards":
                    yellow_by_team_id[team_id] = stat.get("value")
                elif stat.get("type") == "Red Cards":
                    red_by_team_id[team_id] = stat.get("value")

        def _total_cards(team_id):
            yellow = yellow_by_team_id.get(team_id)
            red = red_by_team_id.get(team_id)
            if yellow is None or red is None:
                return None
            return yellow + red

        home_cards = _total_cards(home_id)
        away_cards = _total_cards(away_id)
        if home_cards is None or away_cards is None:
            return 0

        result.home_cards = home_cards
        result.away_cards = away_cards
        return 1

    def _store_injuries(self, db: Session, fixture_id: int, injuries: list) -> int:
        rows = 0
        for entry in injuries:
            player = entry.get("player") or {}
            name = player.get("name")
            if not name:
                continue
            team_name = (entry.get("team") or {}).get("name", "")
            db.add(Lineup(
                fixture_id=fixture_id, team_name=team_name, player_name=name,
                position=player.get("type"), status="injured",
            ))
            rows += 1
        return rows


def api_football_source() -> ApiFootballSource:
    return ApiFootballSource()
