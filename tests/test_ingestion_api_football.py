from datetime import datetime, timezone

import responses

from db.models import Fixture, Lineup
from ingestion.api_football import AF_BASE, LEAGUE_IDS, ApiFootballSource
from ingestion.base import RateLimitedSession


def _fast_source() -> ApiFootballSource:
    return ApiFootballSource(session=RateLimitedSession(min_interval_seconds=0))


EMPTY_FIXTURES = {"response": []}

PL_FIXTURES = {
    "response": [
        {
            "fixture": {"id": 5001, "date": "2026-12-20T15:00:00+00:00"},
            "teams": {"home": {"name": "Arsenal"}, "away": {"name": "Chelsea"}},
        }
    ]
}

LINEUPS = {
    "response": [
        {
            "team": {"name": "Arsenal"},
            "startXI": [{"player": {"id": 1, "name": "Bukayo Saka", "pos": "M"}}],
            "substitutes": [{"player": {"id": 2, "name": "Reiss Nelson", "pos": "F"}}],
        },
        {
            "team": {"name": "Chelsea"},
            "startXI": [{"player": {"id": 10, "name": "Cole Palmer", "pos": "M"}}],
            "substitutes": [],
        },
    ]
}

INJURIES = {
    "response": [
        {"player": {"id": 3, "name": "Declan Rice", "type": "Hamstring"}, "team": {"name": "Arsenal"}},
    ]
}


def _mock_league(code: str, fixtures=EMPTY_FIXTURES, lineups=None, injuries=None):
    league_id = LEAGUE_IDS[code]
    responses.add(
        responses.GET, f"{AF_BASE}/fixtures",
        match=[responses.matchers.query_param_matcher({"league": str(league_id)}, strict_match=False)],
        json=fixtures, status=200,
    )
    for af_fx in fixtures.get("response", []):
        af_id = af_fx["fixture"]["id"]
        responses.add(
            responses.GET, f"{AF_BASE}/fixtures/lineups",
            match=[responses.matchers.query_param_matcher({"fixture": str(af_id)})],
            json=lineups or EMPTY_FIXTURES, status=200,
        )
        responses.add(
            responses.GET, f"{AF_BASE}/injuries",
            match=[responses.matchers.query_param_matcher({"fixture": str(af_id)})],
            json=injuries or EMPTY_FIXTURES, status=200,
        )


def _mock_all_leagues(active_code: str, **kwargs):
    _mock_league(active_code, **kwargs)
    for code in LEAGUE_IDS:
        if code != active_code:
            _mock_league(code)


def _seed_fixture(db) -> int:
    """Simulates football_data.py having already ingested this fixture on an earlier tick."""
    fixture = Fixture(
        sport="football", source="football_data", source_event_id="1001",
        competition_code="PL", competition_name="Premier League",
        home_name="Arsenal", away_name="Chelsea",
        kickoff_utc=datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc),
        status="SCHEDULED",
    )
    db.add(fixture)
    db.flush()
    return fixture.id


@responses.activate
def test_fetch_validate_store_lineups_and_injuries(db, tmp_path, monkeypatch):
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    fixture_id = _seed_fixture(db)
    _mock_all_leagues("PL", fixtures=PL_FIXTURES, lineups=LINEUPS, injuries=INJURIES)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0, date="2026-12-20")
    assert source.validate(raw) is True

    n = source.store(db, raw)
    db.commit()
    assert n > 0

    rows = db.query(Lineup).filter_by(fixture_id=fixture_id).all()
    seen = {(r.player_name, r.status) for r in rows}
    assert ("Bukayo Saka", "starting") in seen
    assert ("Reiss Nelson", "bench") in seen
    assert ("Cole Palmer", "starting") in seen
    assert ("Declan Rice", "injured") in seen


@responses.activate
def test_unmatched_fixture_is_skipped(db, tmp_path, monkeypatch):
    """No Fixture row exists yet (football_data.py hasn't ingested it) -- API-Football's lineup
    data for it must be skipped, not attached to nothing or crash."""
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    _mock_all_leagues("PL", fixtures=PL_FIXTURES, lineups=LINEUPS, injuries=INJURIES)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0, date="2026-12-20")
    n = source.store(db, raw)
    db.commit()

    assert n == 0
    assert db.query(Lineup).count() == 0


@responses.activate
def test_store_is_idempotent_snapshot(db, tmp_path, monkeypatch):
    """Two scheduler ticks before kickoff must replace the lineup snapshot, not duplicate it --
    a 'doubtful' flag correctly disappears once a later fetch shows the player starting."""
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    fixture_id = _seed_fixture(db)
    _mock_all_leagues("PL", fixtures=PL_FIXTURES, lineups=LINEUPS, injuries=INJURIES)
    _mock_all_leagues("PL", fixtures=PL_FIXTURES, lineups=LINEUPS, injuries=INJURIES)

    source = _fast_source()
    for _ in range(2):
        raw = source.fetch(ttl_seconds=0, date="2026-12-20")
        source.store(db, raw)
        db.commit()

    rows = db.query(Lineup).filter_by(fixture_id=fixture_id, player_name="Bukayo Saka").all()
    assert len(rows) == 1
