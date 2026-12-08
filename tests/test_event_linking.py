from datetime import datetime, timedelta, timezone

from db.models import OddsHistory
from ingestion.event_linking import find_event_id, odds_market_key, outcome_name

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


def test_outcome_name_resolves_h2h():
    assert outcome_name("home_win", "Arsenal", "Chelsea") == "Arsenal"
    assert outcome_name("draw", "Arsenal", "Chelsea") == "Draw"
    assert outcome_name("away_win", "Arsenal", "Chelsea") == "Chelsea"


def test_outcome_name_resolves_totals():
    assert outcome_name("over_2.5", "Arsenal", "Chelsea") == "Over 2.5"
    assert outcome_name("under_1.5", "Arsenal", "Chelsea") == "Under 1.5"


def test_outcome_name_resolves_btts():
    assert outcome_name("btts_yes", "Arsenal", "Chelsea") == "Yes"
    assert outcome_name("btts_no", "Arsenal", "Chelsea") == "No"


def test_outcome_name_resolves_handicap():
    assert outcome_name("home_handicap_-1.5", "Arsenal", "Chelsea") == "Arsenal -1.5"
    assert outcome_name("away_handicap_1.5", "Arsenal", "Chelsea") == "Chelsea +1.5"
    assert outcome_name("home_handicap_0.5", "Arsenal", "Chelsea") == "Arsenal +0.5"


def test_outcome_name_is_none_for_a_market_it_does_not_recognize():
    assert outcome_name("asian_handicap_home", "Arsenal", "Chelsea") is None


def test_outcome_name_resolves_corners_and_cards():
    assert outcome_name("corners_over_9.5", "Arsenal", "Chelsea") == "Over 9.5"
    assert outcome_name("corners_under_10.5", "Arsenal", "Chelsea") == "Under 10.5"
    assert outcome_name("cards_over_3.5", "Arsenal", "Chelsea") == "Over 3.5"
    assert outcome_name("cards_under_4.5", "Arsenal", "Chelsea") == "Under 4.5"


def test_odds_market_key_groups_each_pick_market():
    assert odds_market_key("home_win") == "h2h"
    assert odds_market_key("draw") == "h2h"
    assert odds_market_key("away_win") == "h2h"
    assert odds_market_key("btts_yes") == "btts"
    assert odds_market_key("btts_no") == "btts"
    assert odds_market_key("over_2.5") == "totals"
    assert odds_market_key("under_1.5") == "totals"
    assert odds_market_key("home_handicap_-1.5") == "spreads"
    assert odds_market_key("away_handicap_1.5") == "spreads"
    assert odds_market_key("corners_over_9.5") == "alternate_totals_corners"
    assert odds_market_key("corners_under_10.5") == "alternate_totals_corners"
    assert odds_market_key("cards_over_3.5") == "alternate_totals_cards"
    assert odds_market_key("cards_under_4.5") == "alternate_totals_cards"
    assert odds_market_key("asian_handicap_home") is None
