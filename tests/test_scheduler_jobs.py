from datetime import datetime, timedelta, timezone

from db.models import Fixture, OddsHistory
from scheduler.jobs import MATCH_DAY_WINDOW, _match_day_soon, _upcoming_extra_market_event_refs


def _fixture(**overrides) -> Fixture:
    defaults = dict(
        sport="football", source="football_data", source_event_id="1",
        competition_code="PL", competition_name="Premier League",
        home_name="Arsenal", away_name="Chelsea", status="SCHEDULED",
    )
    defaults.update(overrides)
    return Fixture(**defaults)


def test_match_day_soon_true_when_kickoff_within_window(db):
    now = datetime.now(timezone.utc)
    db.add(_fixture(source_event_id="1", kickoff_utc=now + timedelta(hours=5)))
    db.flush()
    assert _match_day_soon(db) is True


def test_match_day_soon_false_when_nothing_scheduled(db):
    assert _match_day_soon(db) is False


def test_match_day_soon_false_when_next_kickoff_is_beyond_window(db):
    now = datetime.now(timezone.utc)
    db.add(_fixture(source_event_id="2", kickoff_utc=now + MATCH_DAY_WINDOW + timedelta(hours=1)))
    db.flush()
    assert _match_day_soon(db) is False


def test_match_day_soon_ignores_non_scheduled_fixtures(db):
    """A postponed fixture with a future kickoff_utc shouldn't count as 'soon' -- nothing is
    actually going to be played, so status must be SCHEDULED, not just a future timestamp."""
    now = datetime.now(timezone.utc)
    db.add(_fixture(source_event_id="3", kickoff_utc=now + timedelta(hours=5), status="POSTPONED"))
    db.flush()
    assert _match_day_soon(db) is False


def _h2h_odds_row(event_id, outcome, observed_at):
    return OddsHistory(
        sport="football", event_id=event_id, bookmaker="pinnacle", market="h2h",
        outcome=outcome, price=2.0, observed_at=observed_at,
    )


def test_extra_market_event_refs_resolves_fixtures_inside_the_lead_window(db):
    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(hours=1)  # inside the default 2h lead window
    db.add(_fixture(source_event_id="1", kickoff_utc=kickoff))
    db.add_all([
        _h2h_odds_row("evt-1", "Arsenal", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Draw", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Chelsea", kickoff - timedelta(hours=1)),
    ])
    db.flush()

    refs = _upcoming_extra_market_event_refs(db)

    assert refs == [("soccer_epl", "evt-1")]


def test_extra_market_event_refs_skips_fixtures_outside_the_lead_window(db):
    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(hours=10)  # default lead window is 2h
    db.add(_fixture(source_event_id="1", kickoff_utc=kickoff))
    db.add_all([
        _h2h_odds_row("evt-1", "Arsenal", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Draw", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Chelsea", kickoff - timedelta(hours=1)),
    ])
    db.flush()

    assert _upcoming_extra_market_event_refs(db) == []


def test_extra_market_event_refs_skips_a_fixture_with_no_resolvable_odds_api_event(db):
    # inside the lead window, but odds_api.py hasn't captured h2h odds for it yet -- no event id
    # to call the per-event endpoint with, so it must be skipped, not crash or raise.
    now = datetime.now(timezone.utc)
    db.add(_fixture(source_event_id="1", kickoff_utc=now + timedelta(hours=1)))
    db.flush()

    assert _upcoming_extra_market_event_refs(db) == []


def test_extra_market_event_refs_covers_every_tracked_competition_not_just_pl(db):
    """Added 2026-12-08, per the "every big league" request -- a La Liga fixture must resolve
    with its own sport_key (soccer_spain_la_liga), not be skipped as it was when this helper was
    scoped to PRIMARY_COMPETITION_CODE alone."""
    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(hours=1)
    db.add(_fixture(source_event_id="1", kickoff_utc=kickoff, competition_code="PD", competition_name="La Liga"))
    db.add_all([
        _h2h_odds_row("evt-1", "Arsenal", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Draw", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Chelsea", kickoff - timedelta(hours=1)),
    ])
    db.flush()

    assert _upcoming_extra_market_event_refs(db) == [("soccer_spain_la_liga", "evt-1")]


def test_extra_market_event_refs_ignores_a_competition_outside_the_tracked_list(db):
    now = datetime.now(timezone.utc)
    kickoff = now + timedelta(hours=1)
    db.add(_fixture(source_event_id="1", kickoff_utc=kickoff, competition_code="XX", competition_name="Untracked"))
    db.add_all([
        _h2h_odds_row("evt-1", "Arsenal", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Draw", kickoff - timedelta(hours=1)),
        _h2h_odds_row("evt-1", "Chelsea", kickoff - timedelta(hours=1)),
    ])
    db.flush()

    assert _upcoming_extra_market_event_refs(db) == []
