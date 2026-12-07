import responses

from db.models import Fixture, Result
from ingestion.base import RateLimitedSession
from ingestion.football_data import FD_BASE, FootballDataSource


def _fast_source() -> FootballDataSource:
    # min_interval_seconds=0: these tests check parsing/storage, not production throttling.
    return FootballDataSource(session=RateLimitedSession(min_interval_seconds=0))

SCHEDULED = {
    "matches": [
        {
            "id": 1001,
            "utcDate": "2026-12-20T15:00:00Z",
            "status": "SCHEDULED",
            "homeTeam": {"name": "Arsenal"},
            "awayTeam": {"name": "Chelsea"},
        }
    ]
}

FINISHED = {
    "matches": [
        {
            "id": 999,
            "utcDate": "2026-12-01T15:00:00Z",
            "status": "FINISHED",
            "homeTeam": {"name": "Liverpool"},
            "awayTeam": {"name": "Everton"},
            "score": {"duration": "REGULAR", "fullTime": {"home": 2, "away": 1}},
        },
        {
            "id": 1000,
            "utcDate": "2026-12-01T18:00:00Z",
            "status": "FINISHED",
            "homeTeam": {"name": "Man City"},
            "awayTeam": {"name": "Spurs"},
            # Went to extra time -- regularTime should be used for settlement, not fullTime.
            "score": {
                "duration": "EXTRA_TIME",
                "fullTime": {"home": 2, "away": 1},
                "regularTime": {"home": 1, "away": 1},
            },
        },
    ]
}

EMPTY = {"matches": []}


def _mock_competition(code: str, scheduled=EMPTY, finished=EMPTY):
    responses.add(
        responses.GET, f"{FD_BASE}/competitions/{code}/matches",
        match=[responses.matchers.query_param_matcher({"status": "SCHEDULED"})],
        json=scheduled, status=200,
    )
    responses.add(
        responses.GET, f"{FD_BASE}/competitions/{code}/matches",
        match=[responses.matchers.query_param_matcher({"status": "FINISHED"})],
        json=finished, status=200,
    )


@responses.activate
def test_fetch_validate_store_fixtures_and_results(db, tmp_path, monkeypatch):
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    _mock_competition("PL", scheduled=SCHEDULED, finished=FINISHED)
    for code in ["PD", "SA", "BL1", "FL1", "CL", "WC", "EC"]:
        _mock_competition(code)

    source = _fast_source()
    raw = source.fetch(ttl_seconds=0)
    assert source.validate(raw) is True

    n = source.store(db, raw)
    db.commit()
    assert n > 0

    fixtures = db.query(Fixture).order_by(Fixture.source_event_id).all()
    assert {f.source_event_id for f in fixtures} == {"999", "1000", "1001"}

    scheduled_fixture = db.query(Fixture).filter_by(source_event_id="1001").one()
    assert scheduled_fixture.status == "SCHEDULED"
    assert scheduled_fixture.home_name == "Arsenal"

    # Regular-time result, no extra time.
    r1 = db.query(Result).join(Fixture).filter(Fixture.source_event_id == "999").one()
    assert (r1.home_score, r1.away_score) == (2, 1)
    assert r1.settled_on_regular_time is True

    # Extra-time match: settled score must come from regularTime (1-1), not fullTime (2-1).
    r2 = db.query(Result).join(Fixture).filter(Fixture.source_event_id == "1000").one()
    assert (r2.home_score, r2.away_score) == (1, 1)
    assert r2.settled_on_regular_time is True


@responses.activate
def test_upsert_is_idempotent(db, tmp_path, monkeypatch):
    """Running fetch+store twice (e.g. two scheduler ticks) must not create duplicate fixtures."""
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    _mock_competition("PL", scheduled=SCHEDULED)
    for code in ["PD", "SA", "BL1", "FL1", "CL", "WC", "EC"]:
        _mock_competition(code)

    source = _fast_source()
    for _ in range(2):
        raw = source.fetch(ttl_seconds=0)
        source.store(db, raw)
        db.commit()

    fixtures = db.query(Fixture).filter_by(source_event_id="1001").all()
    assert len(fixtures) == 1
