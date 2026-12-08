import responses

from db.models import OddsHistory, RawSnapshot
from ingestion.odds_api import BASE_URL, OddsApiEventMarketsSource, OddsApiSource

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


SAMPLE_EVENT_MULTI_MARKET = [
    {
        "id": "evt456",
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
                    },
                    {
                        "key": "totals",
                        "outcomes": [
                            {"name": "Over", "price": 1.95, "point": 2.5},
                            {"name": "Under", "price": 1.87, "point": 2.5},
                        ],
                    },
                    {
                        "key": "btts",
                        "outcomes": [
                            {"name": "Yes", "price": 1.8},
                            {"name": "No", "price": 2.0},
                        ],
                    },
                    {
                        "key": "spreads",
                        "outcomes": [
                            {"name": "Arsenal", "price": 1.95, "point": -0.5},
                            {"name": "Chelsea", "price": 1.87, "point": 0.5},
                        ],
                    },
                    {
                        # a market not on this plan/account -- must be skipped, never crash
                        "key": "alternate_totals",
                        "outcomes": [{"name": "Over", "price": 1.9, "point": -1.0}],
                    },
                ],
            }
        ],
    }
]


@responses.activate
def test_store_ingests_totals_btts_and_spreads_alongside_h2h(db, tmp_path, monkeypatch):
    monkeypatch.setenv("INGESTION_CACHE_DIR", str(tmp_path))
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    responses.add(
        responses.GET,
        f"{BASE_URL}/soccer_epl/odds",
        json=SAMPLE_EVENT_MULTI_MARKET,
        status=200,
    )

    source = OddsApiSource(sport="football", sport_keys=["soccer_epl"])
    raw = source.fetch(ttl_seconds=0)
    n = source.store(db, raw)
    db.commit()

    # 3 h2h + 2 totals + 2 btts + 2 spreads = 9; the unknown "alternate_totals" market is skipped
    assert n == 9

    history = db.query(OddsHistory).filter_by(event_id="evt456").all()
    assert len(history) == 9
    by_market = {}
    for row in history:
        by_market.setdefault(row.market, set()).add(row.outcome)

    assert by_market["h2h"] == {"Arsenal", "Draw", "Chelsea"}
    assert by_market["totals"] == {"Over 2.5", "Under 2.5"}
    assert by_market["btts"] == {"Yes", "No"}
    assert by_market["spreads"] == {"Arsenal -0.5", "Chelsea +0.5"}
    assert "alternate_totals" not in by_market


@responses.activate
def test_validate_false_on_empty_response(tmp_path, monkeypatch):
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    responses.add(responses.GET, f"{BASE_URL}/soccer_epl/odds", json=[], status=200)

    source = OddsApiSource(sport="football", sport_keys=["soccer_epl"])
    raw = source.fetch(ttl_seconds=0)
    assert source.validate(raw) is False


SAMPLE_EVENT_ODDS_RESPONSE = {
    "id": "evt789",
    "sport_key": "soccer_epl",
    "home_team": "Arsenal",
    "away_team": "Chelsea",
    "bookmakers": [
        {
            "key": "pinnacle",
            "title": "Pinnacle",
            "markets": [
                {
                    "key": "alternate_totals_corners",
                    "outcomes": [
                        {"name": "Over", "price": 1.9, "point": 9.5},
                        {"name": "Under", "price": 1.9, "point": 9.5},
                    ],
                },
                {
                    "key": "alternate_totals_cards",
                    "outcomes": [
                        {"name": "Over", "price": 1.85, "point": 3.5},
                        {"name": "Under", "price": 1.95, "point": 3.5},
                    ],
                },
                {
                    # a corners/cards market this class doesn't fetch yet (no model output for
                    # it) -- must be skipped, never crash
                    "key": "corners_1x2",
                    "outcomes": [{"name": "Arsenal", "price": 2.1}],
                },
            ],
        }
    ],
}


@responses.activate
def test_event_markets_source_fetches_and_stores_corners_and_cards(db, tmp_path, monkeypatch):
    monkeypatch.setenv("INGESTION_CACHE_DIR", str(tmp_path))
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    responses.add(
        responses.GET,
        f"{BASE_URL}/soccer_epl/events/evt789/odds",
        json=SAMPLE_EVENT_ODDS_RESPONSE,
        status=200,
    )

    source = OddsApiEventMarketsSource()
    raw = source.fetch(event_refs=[("soccer_epl", "evt789")], ttl_seconds=0)
    assert source.validate(raw) is True

    n = source.store(db, raw)
    db.commit()
    # 2 corners outcomes + 2 cards outcomes; corners_1x2 is skipped (no model for it yet)
    assert n == 4

    history = db.query(OddsHistory).filter_by(event_id="evt789").all()
    by_market = {}
    for row in history:
        by_market.setdefault(row.market, set()).add(row.outcome)

    assert by_market["alternate_totals_corners"] == {"Over 9.5", "Under 9.5"}
    assert by_market["alternate_totals_cards"] == {"Over 3.5", "Under 3.5"}
    assert "corners_1x2" not in by_market


@responses.activate
def test_event_markets_source_validate_false_when_no_event_resolved(tmp_path, monkeypatch):
    import ingestion.base as base_mod
    monkeypatch.setattr(base_mod, "CACHE_DIR", str(tmp_path))

    responses.add(
        responses.GET, f"{BASE_URL}/soccer_epl/events/missing-evt/odds",
        json={"message": "Event not found"}, status=404,
    )

    source = OddsApiEventMarketsSource()
    raw = source.fetch(event_refs=[("soccer_epl", "missing-evt")], ttl_seconds=0)
    assert source.validate(raw) is False
