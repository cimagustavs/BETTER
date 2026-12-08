from datetime import datetime, timezone

import responses

from db.models import Fixture, Lineup, Result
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

PL_FIXTURES_FINISHED = {
    "response": [
        {
            "fixture": {"id": 5001, "date": "2026-12-20T15:00:00+00:00", "status": {"short": "FT"}},
            "teams": {
                "home": {"id": 42, "name": "Arsenal"}, "away": {"id": 49, "name": "Chelsea"},
            },
        }
    ]
}

STATISTICS = {
    "response": [
        {"team": {"id": 42}, "statistics": [
            {"type": "Shots on Goal", "value": 5}, {"type": "Corner Kicks", "value": 7},
            {"type": "Yellow Cards", "value": 2}, {"type": "Red Cards", "value": 0},
        ]},
        {"team": {"id": 49}, "statistics": [
            {"type": "Corner Kicks", "value": 3},
            {"type": "Yellow Cards", "value": 3}, {"type": "Red Cards", "value": 1},
        ]},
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


def _mock_league(code: str, fixtures=EMPTY_FIXTURES, lineups=None, injuries=None, statistics=None):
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
        if (af_fx["fixture"].get("status") or {}).get("short") in ("FT", "AET", "PEN"):
            responses.add(
                responses.GET, f"{AF_BASE}/fixtures/statistics",
                match=[responses.matchers.query_param_matcher({"fixture": str(af_id)})],
                json=statistics or EMPTY_FIXTURES, status=200,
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


@responses.activate
def test_fetch_validate_store_corner_statistics_for_finished_fixtures(db, tmp_path, monkeypatch):
    """A finished fixture's /fixtures/statistics response must land on the matching Result row's
    home_corners/away_corners AND home_cards/away_cards (yellow + red summed per team), matched
    by team id (not list order)."""
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    fixture_id = _seed_fixture(db)
    db.add(Result(fixture_id=fixture_id, home_score=2, away_score=1))
    db.flush()
    _mock_all_leagues("PL", fixtures=PL_FIXTURES_FINISHED, statistics=STATISTICS)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0, date="2026-12-20")
    assert source.validate(raw) is True

    n = source.store(db, raw)
    db.commit()
    assert n > 0

    result = db.query(Result).filter_by(fixture_id=fixture_id).one()
    assert result.home_corners == 7
    assert result.away_corners == 3
    assert result.home_cards == 2  # 2 yellow + 0 red
    assert result.away_cards == 4  # 3 yellow + 1 red


@responses.activate
def test_corners_skipped_gracefully_when_no_result_row_exists_yet(db, tmp_path, monkeypatch):
    """football_data.py hasn't ingested this match's score yet -- no Result row to attach corners
    to. Must be skipped (0 rows), not crash, and retried on a later tick."""
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    fixture_id = _seed_fixture(db)
    _mock_all_leagues("PL", fixtures=PL_FIXTURES_FINISHED, statistics=STATISTICS)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0, date="2026-12-20")
    n = source.store(db, raw)
    db.commit()

    assert n == 0
    assert db.query(Result).filter_by(fixture_id=fixture_id).count() == 0


@responses.activate
def test_corners_skipped_gracefully_when_a_team_has_no_corner_stat(db, tmp_path, monkeypatch):
    """API-Football returns null/missing for a stat it didn't track -- must not write a partial
    or zero-filled corner count."""
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    fixture_id = _seed_fixture(db)
    db.add(Result(fixture_id=fixture_id, home_score=2, away_score=1))
    db.flush()
    incomplete_statistics = {
        "response": [
            {"team": {"id": 42}, "statistics": [{"type": "Corner Kicks", "value": 7}]},
            {"team": {"id": 49}, "statistics": [{"type": "Shots on Goal", "value": 4}]},
        ]
    }
    _mock_all_leagues("PL", fixtures=PL_FIXTURES_FINISHED, statistics=incomplete_statistics)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0, date="2026-12-20")
    source.store(db, raw)
    db.commit()

    result = db.query(Result).filter_by(fixture_id=fixture_id).one()
    assert result.home_corners is None
    assert result.away_corners is None


@responses.activate
def test_cards_skipped_gracefully_when_a_team_is_missing_red_cards(db, tmp_path, monkeypatch):
    """A missing "Red Cards" entry (the common case -- most matches have zero red cards) is
    treated the same as untracked data, not assumed to be zero -- see _store_cards's own
    docstring for why that's the deliberate, documented tradeoff."""
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    fixture_id = _seed_fixture(db)
    db.add(Result(fixture_id=fixture_id, home_score=2, away_score=1))
    db.flush()
    incomplete_statistics = {
        "response": [
            {"team": {"id": 42}, "statistics": [{"type": "Yellow Cards", "value": 2}]},  # no Red Cards entry
            {"team": {"id": 49}, "statistics": [{"type": "Yellow Cards", "value": 1}, {"type": "Red Cards", "value": 0}]},
        ]
    }
    _mock_all_leagues("PL", fixtures=PL_FIXTURES_FINISHED, statistics=incomplete_statistics)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0, date="2026-12-20")
    source.store(db, raw)
    db.commit()

    result = db.query(Result).filter_by(fixture_id=fixture_id).one()
    assert result.home_cards is None
    assert result.away_cards is None


@responses.activate
def test_cards_skipped_gracefully_when_no_result_row_exists_yet(db, tmp_path, monkeypatch):
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    fixture_id = _seed_fixture(db)
    _mock_all_leagues("PL", fixtures=PL_FIXTURES_FINISHED, statistics=STATISTICS)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0, date="2026-12-20")
    n = source.store(db, raw)
    db.commit()

    assert n == 0
    assert db.query(Result).filter_by(fixture_id=fixture_id).count() == 0
