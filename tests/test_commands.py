from datetime import datetime, timedelta, timezone

from config import get_float, set_value
from db.models import Fixture, MLModel, Pick, RawSnapshot, Result, Settlement
from bot.commands.admin import scraper_health
from bot.commands.bankroll import get_balance, set_balance
from bot.commands.betslip import candidate_legs
from bot.commands.match import build_match_reply, find_upcoming_fixture
from bot.commands.model import model_summary
from bot.commands.picks import recent_picks
from bot.commands.record import record_summary
from models import registry

SPORT = "football"
COMP = "PL"
KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea", status="SCHEDULED", kickoff=KICKOFF):
    fixture = Fixture(
        sport=SPORT, source="football_data", source_event_id=event_id,
        competition_code=COMP, competition_name="Premier League",
        home_name=home, away_name=away, kickoff_utc=kickoff, status=status,
    )
    db.add(fixture)
    db.flush()
    return fixture


def _pick(db, event_id="fd-1", market="home_win"):
    pick = Pick(
        sport=SPORT, event_id=event_id, market=market, model_prob=0.55, book_price=2.0,
        book_name="pinnacle", edge=0.05, kelly_stake=0.02, tier="silver",
    )
    db.add(pick)
    db.flush()
    return pick


# --- picks.py --------------------------------------------------------------

def test_recent_picks_orders_newest_first_and_respects_limit(db):
    _fixture(db, event_id="fd-1")
    _fixture(db, event_id="fd-2", home="Liverpool", away="Everton")
    p1 = _pick(db, event_id="fd-1", market="home_win")
    p1.posted_at = datetime.now(timezone.utc) - timedelta(hours=1)
    p2 = _pick(db, event_id="fd-2", market="away_win")
    p2.posted_at = datetime.now(timezone.utc)
    db.flush()

    rows = recent_picks(db, limit=1)

    assert len(rows) == 1
    assert rows[0][0].id == p2.id


def test_recent_picks_filters_by_sport(db):
    _fixture(db, event_id="fd-1")
    _pick(db, event_id="fd-1")
    assert recent_picks(db, sport="ufc") == []


# --- match.py ----------------------------------------------------------

def test_find_upcoming_fixture_finds_a_future_scheduled_match(db):
    _fixture(db, event_id="fd-1", kickoff=datetime.now(timezone.utc) + timedelta(hours=1))
    found = find_upcoming_fixture(db, "Arsenal", "Chelsea")
    assert found is not None
    assert found.source_event_id == "fd-1"


def test_find_upcoming_fixture_finds_a_match_in_any_tracked_competition(db):
    """Not just PL -- scheduler.picks.TRACKED_COMPETITION_CODES covers every big league now."""
    fixture = _fixture(db, event_id="fd-1", kickoff=datetime.now(timezone.utc) + timedelta(hours=1))
    fixture.competition_code, fixture.competition_name = "PD", "La Liga"
    db.flush()
    found = find_upcoming_fixture(db, "Arsenal", "Chelsea")
    assert found is not None
    assert found.source_event_id == "fd-1"


def test_find_upcoming_fixture_ignores_past_fixtures(db):
    _fixture(db, event_id="fd-1", kickoff=datetime.now(timezone.utc) - timedelta(hours=1), status="FINISHED")
    assert find_upcoming_fixture(db, "Arsenal", "Chelsea") is None


def test_build_match_reply_is_a_string_when_no_fixture_is_scheduled(db):
    reply = build_match_reply(db, "Arsenal", "Chelsea")
    assert isinstance(reply, str)
    assert "No upcoming" in reply


def test_build_match_reply_is_a_string_when_no_champion_exists(db):
    _fixture(db, event_id="fd-1", kickoff=datetime.now(timezone.utc) + timedelta(hours=1))
    reply = build_match_reply(db, "Arsenal", "Chelsea")
    assert isinstance(reply, str)
    assert "Not enough data" in reply


# --- record.py -----------------------------------------------------------

def test_record_summary_is_empty_with_no_settlements(db):
    assert record_summary(db) == {"n": 0}


def test_record_summary_computes_hit_rate_and_profit(db):
    _fixture(db, event_id="fd-1")
    _fixture(db, event_id="fd-2", home="Liverpool", away="Everton")
    win = _pick(db, event_id="fd-1", market="home_win")
    loss = _pick(db, event_id="fd-2", market="away_win")
    db.add(Settlement(pick_id=win.id, hit=True, profit_units=1.0, clv=0.02))
    db.add(Settlement(pick_id=loss.id, hit=False, profit_units=-1.0, clv=None))
    db.flush()

    summary = record_summary(db)

    assert summary["n"] == 2
    assert summary["wins"] == 1
    assert summary["hit_rate"] == 0.5
    assert summary["profit_units"] == 0.0
    assert summary["mean_clv"] == 0.02
    assert summary["clv_n"] == 1


# --- model.py --------------------------------------------------------------

def test_model_summary_reports_no_champion_when_none_exists(db):
    summaries = model_summary(db)
    assert all(s["status"] == "no champion yet" for s in summaries)


def test_model_summary_reports_one_entry_per_tracked_competition_and_family(db):
    from scheduler.picks import TRACKED_COMPETITION_CODES
    from bot.commands.model import TRACKED_FAMILIES

    summaries = model_summary(db)
    assert len(summaries) == len(TRACKED_COMPETITION_CODES) * len(TRACKED_FAMILIES)
    assert {s["competition_code"] for s in summaries} == set(TRACKED_COMPETITION_CODES)


def test_model_summary_reports_the_champions_version_and_metrics(db):
    model = registry.register_model(
        db, sport=SPORT, family="poisson_elo_form", competition_code="PL", version="v1",
        metrics={"calibration_alpha": 0.3},
    )
    registry.promote(db, model)

    summaries = model_summary(db)
    poisson = next(s for s in summaries if s["family"] == "poisson_elo_form" and s["competition_code"] == "PL")
    assert poisson["version"] == "v1"
    assert poisson["metrics"]["calibration_alpha"] == 0.3


def test_model_summary_keeps_different_competitions_independent(db):
    pl_model = registry.register_model(
        db, sport=SPORT, family="poisson_elo_form", competition_code="PL", version="v1", metrics={},
    )
    registry.promote(db, pl_model)

    summaries = model_summary(db)
    pl_entry = next(s for s in summaries if s["family"] == "poisson_elo_form" and s["competition_code"] == "PL")
    pd_entry = next(s for s in summaries if s["family"] == "poisson_elo_form" and s["competition_code"] == "PD")
    assert pl_entry["version"] == "v1"
    assert pd_entry["status"] == "no champion yet"


# --- bankroll.py -------------------------------------------------------

def test_get_balance_defaults_to_zero(db):
    assert get_balance(db, "user-1") == 0.0


def test_set_balance_persists_and_ledgers_the_change(db):
    from db.models import BankrollLedger

    set_balance(db, "user-1", 100.0)
    assert get_balance(db, "user-1") == 100.0

    set_balance(db, "user-1", 150.0)
    assert get_balance(db, "user-1") == 150.0

    ledger = db.query(BankrollLedger).filter(BankrollLedger.user_id == "user-1").order_by(BankrollLedger.id).all()
    assert [row.delta for row in ledger] == [100.0, 50.0]


# --- admin.py ----------------------------------------------------------

def test_scraper_health_reports_the_latest_fetch_per_source(db):
    db.add(RawSnapshot(source="odds_api", sport=SPORT, endpoint="/x", payload={}, fetched_at=datetime(2026, 1, 1, tzinfo=timezone.utc)))
    db.add(RawSnapshot(source="odds_api", sport=SPORT, endpoint="/x", payload={}, fetched_at=datetime(2026, 1, 2, tzinfo=timezone.utc)))
    db.add(RawSnapshot(source="football_data", sport=SPORT, endpoint="/y", payload={}, fetched_at=datetime(2026, 1, 3, tzinfo=timezone.utc)))
    db.flush()

    health = scraper_health(db)

    assert health["odds_api"] == datetime(2026, 1, 2, tzinfo=timezone.utc)
    assert health["football_data"] == datetime(2026, 1, 3, tzinfo=timezone.utc)


def test_scraper_health_is_empty_with_no_snapshots(db):
    assert scraper_health(db) == {}


def test_admin_set_threshold_roundtrips_through_config(db):
    set_value(db, "min_edge", "0.05", updated_by="tester")
    assert get_float(db, "min_edge", 0.0) == 0.05


# --- betslip.py ----------------------------------------------------------

def test_candidate_legs_takes_at_most_one_leg_per_fixture(db):
    _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea")
    p1 = _pick(db, event_id="fd-1", market="home_win")
    p1.posted_at = datetime.now(timezone.utc) - timedelta(hours=2)
    p2 = _pick(db, event_id="fd-1", market="draw")  # same fixture, two markets -- only one must count
    p2.posted_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.flush()

    legs = candidate_legs(db)

    assert len(legs) == 1
    assert legs[0].description == "Draw"  # the most recent of the two picks on this fixture


def test_candidate_legs_orders_newest_first_and_respects_limit(db):
    _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea")
    _fixture(db, event_id="fd-2", home="Liverpool", away="Everton")
    _fixture(db, event_id="fd-3", home="City", away="Spurs")
    p1 = _pick(db, event_id="fd-1", market="home_win")
    p1.posted_at = datetime.now(timezone.utc) - timedelta(hours=3)
    p2 = _pick(db, event_id="fd-2", market="away_win")
    p2.posted_at = datetime.now(timezone.utc) - timedelta(hours=2)
    p3 = _pick(db, event_id="fd-3", market="draw")
    p3.posted_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.flush()

    legs = candidate_legs(db, limit=2)

    assert len(legs) == 2
    assert legs[0].description == "Draw"            # fd-3, most recent
    assert legs[1].description == "Everton to win"   # fd-2, second most recent


def test_candidate_legs_is_empty_with_no_picks(db):
    assert candidate_legs(db) == []
