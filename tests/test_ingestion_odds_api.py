import responses

from db.models import OddsHistory, RawSnapshot
from ingestion.odds_api import BASE_URL, OddsApiSource

SAMPLE_EVENT = [
    {
        "id": "evt123",
        "sport_key": "soccer_epl",
        "home_team": "Arsenal",
        "away_team": "Chelsea",
        "bookmakers": [
            {
                "key": "pinnacle",
                "title": "Pinnacle",
                "markets": [
                    {
                        "key": "h2h",
                        "outcomes": [
                            {"name": "Arsenal", "price": 1.9},
                            {"name": "Draw", "price": 3.6},
                            {"name": "Chelsea", "price": 4.2},
                        ],
                    }
                ],
            }
        ],
    }
]


@responses.activate
def test_fetch_validate_store_round_trip(db, tmp_path, monkeypatch):
    monkeypatch.setenv("INGESTION_CACHE_DIR", str(tmp_path))
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    responses.add(
        responses.GET,
        f"{BASE_URL}/soccer_epl/odds",
        json=SAMPLE_EVENT,
        status=200,
    )

    source = OddsApiSource(sport="football", sport_keys=["soccer_epl"])
    raw = source.fetch(ttl_seconds=0)
    assert source.validate(raw) is True

    n = source.store(db, raw)
    db.commit()
    assert n == 3  # three outcomes (home/draw/away) for the one bookmaker

    history = db.query(OddsHistory).filter_by(event_id="evt123").all()
    assert len(history) == 3
    assert {h.outcome for h in history} == {"Arsenal", "Draw", "Chelsea"}
    assert all(h.bookmaker == "pinnacle" for h in history)

    snapshots = db.query(RawSnapshot).filter_by(source="odds_api").all()
    assert len(snapshots) == 1
    assert snapshots[0].sport == "football"


@responses.activate
def test_validate_false_on_empty_response(tmp_path, monkeypatch):
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    responses.add(responses.GET, f"{BASE_URL}/soccer_epl/odds", json=[], status=200)

    source = OddsApiSource(sport="football", sport_keys=["soccer_epl"])
    raw = source.fetch(ttl_seconds=0)
    assert source.validate(raw) is False
