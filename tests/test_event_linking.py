from datetime import datetime, timedelta, timezone

from db.models import OddsHistory
from ingestion.event_linking import find_event_id

SPORT = "football"
KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def _odds_row(event_id, outcome, observed_at=KICKOFF - timedelta(hours=1), bookmaker="pinnacle"):
    return OddsHistory(
        sport=SPORT, event_id=event_id, bookmaker=bookmaker, market="h2h",
        outcome=outcome, price=2.0, observed_at=observed_at,
    )


def test_finds_the_event_id_matching_both_team_names(db):
    db.add_all([
        _odds_row("evt1", "Arsenal"),
        _odds_row("evt1", "Draw"),
        _odds_row("evt1", "Chelsea"),
    ])
    db.flush()

    event_id = find_event_id(db, SPORT, "Arsenal", "Chelsea", KICKOFF)
    assert event_id == "evt1"


def test_resolves_aliased_names(db):
    db.add_all([
        _odds_row("evt1", "Manchester United"),
        _odds_row("evt1", "Draw"),
        _odds_row("evt1", "Liverpool"),
    ])
    db.flush()

    event_id = find_event_id(db, SPORT, "Man United", "Liverpool", KICKOFF)
    assert event_id == "evt1"


def test_returns_none_when_no_event_matches(db):
    db.add_all([_odds_row("evt1", "Arsenal"), _odds_row("evt1", "Draw"), _odds_row("evt1", "Chelsea")])
    db.flush()

    assert find_event_id(db, SPORT, "Fulham", "Brentford", KICKOFF) is None


def test_returns_none_when_outside_the_time_tolerance(db):
    far_away = KICKOFF - timedelta(days=10)
    db.add_all([
        _odds_row("evt1", "Arsenal", observed_at=far_away),
        _odds_row("evt1", "Draw", observed_at=far_away),
        _odds_row("evt1", "Chelsea", observed_at=far_away),
    ])
    db.flush()

    assert find_event_id(db, SPORT, "Arsenal", "Chelsea", KICKOFF) is None


def test_picks_the_event_observed_closest_to_kickoff_when_teams_met_twice(db):
    # the same two teams, two different fixtures within the tolerance window -- evt2's odds were
    # observed much closer to THIS kickoff, so it should win even though both match on names.
    db.add_all([
        _odds_row("evt1", "Arsenal", observed_at=KICKOFF - timedelta(days=1, hours=23)),
        _odds_row("evt1", "Draw", observed_at=KICKOFF - timedelta(days=1, hours=23)),
        _odds_row("evt1", "Chelsea", observed_at=KICKOFF - timedelta(days=1, hours=23)),
        _odds_row("evt2", "Arsenal", observed_at=KICKOFF - timedelta(minutes=30)),
        _odds_row("evt2", "Draw", observed_at=KICKOFF - timedelta(minutes=30)),
        _odds_row("evt2", "Chelsea", observed_at=KICKOFF - timedelta(minutes=30)),
    ])
    db.flush()

    assert find_event_id(db, SPORT, "Arsenal", "Chelsea", KICKOFF) == "evt2"
