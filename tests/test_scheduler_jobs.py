from datetime import datetime, timedelta, timezone

from db.models import Fixture
from scheduler.jobs import MATCH_DAY_WINDOW, _match_day_soon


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
