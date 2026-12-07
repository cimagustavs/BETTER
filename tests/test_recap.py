import os
from datetime import datetime, timedelta, timezone

from bot.recap import build_recap, render_chart
from db.models import Fixture, Pick, Settlement

SPORT = "football"
NOW = datetime(2026, 1, 15, tzinfo=timezone.utc)


def _fixture(db, event_id):
    fixture = Fixture(
        sport=SPORT, source="football_data", source_event_id=event_id,
        competition_code="PL", competition_name="Premier League",
        home_name="Arsenal", away_name="Chelsea", kickoff_utc=NOW - timedelta(days=10), status="FINISHED",
    )
    db.add(fixture)
    db.flush()
    return fixture


def _settled_pick(db, event_id, hit, profit_units, settled_at, clv=None):
    _fixture(db, event_id)
    pick = Pick(
        sport=SPORT, event_id=event_id, market="home_win", model_prob=0.55, book_price=2.0,
        book_name="pinnacle", edge=0.05, kelly_stake=0.02, tier="silver",
    )
    db.add(pick)
    db.flush()
    db.add(Settlement(pick_id=pick.id, hit=hit, profit_units=profit_units, settled_at=settled_at, clv=clv))
    db.flush()
    return pick


def test_build_recap_with_no_settlements(db):
    stats, series = build_recap(db, as_of=NOW)
    assert stats.n_settled == 0
    assert stats.n_wins == 0
    assert stats.hit_rate is None
    assert stats.week_profit_units == 0.0
    assert stats.all_time_profit_units == 0.0
    assert series == []


def test_build_recap_separates_window_from_all_time(db):
    # one settlement well outside the 7-day window, two inside it
    _settled_pick(db, "old", hit=True, profit_units=5.0, settled_at=NOW - timedelta(days=30))
    _settled_pick(db, "a", hit=True, profit_units=1.0, settled_at=NOW - timedelta(days=2))
    _settled_pick(db, "b", hit=False, profit_units=-1.0, settled_at=NOW - timedelta(days=1))

    stats, series = build_recap(db, as_of=NOW, window_days=7)

    assert stats.n_settled == 2         # only the two within the window
    assert stats.n_wins == 1
    assert stats.hit_rate == 0.5
    assert stats.week_profit_units == 0.0   # +1 - 1
    assert stats.all_time_profit_units == 5.0  # includes the old one too
    assert len(series) == 3


def test_build_recap_series_is_cumulative_and_chronological(db):
    _settled_pick(db, "a", hit=True, profit_units=1.0, settled_at=NOW - timedelta(days=3))
    _settled_pick(db, "b", hit=True, profit_units=2.0, settled_at=NOW - timedelta(days=1))

    _, series = build_recap(db, as_of=NOW)

    assert [v for _, v in series] == [1.0, 3.0]
    assert series[0][0] < series[1][0]


def test_build_recap_ignores_settlements_after_as_of(db):
    _settled_pick(db, "future", hit=True, profit_units=10.0, settled_at=NOW + timedelta(days=1))
    stats, series = build_recap(db, as_of=NOW)
    assert stats.all_time_profit_units == 0.0
    assert series == []


def test_render_chart_writes_a_nonempty_png_for_a_real_series(tmp_path):
    path = str(tmp_path / "chart.png")
    render_chart([(NOW - timedelta(days=1), 1.0), (NOW, 2.0)], path)
    assert os.path.exists(path)
    assert os.path.getsize(path) > 0


def test_render_chart_handles_an_empty_series_without_crashing(tmp_path):
    path = str(tmp_path / "empty.png")
    render_chart([], path)
    assert os.path.exists(path)
    assert os.path.getsize(path) > 0
