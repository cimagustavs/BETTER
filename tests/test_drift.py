"""Correctness tests for monitoring/drift.py -- the drift monitor + auto-pause flag."""
from datetime import datetime, timedelta, timezone

import pytest

from db.models import Pick, Settlement
from monitoring import drift

SPORT = "football"
KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def _settled_pick(db, *, model_prob=0.6, hit=True, clv=0.0, event_id=None):
    event_id = event_id or f"evt-{db.query(Pick).count()}"
    pick = Pick(
        sport=SPORT, event_id=event_id, market="home_win", model_prob=model_prob,
        book_price=2.0, book_name="pinnacle", edge=0.05, kelly_stake=0.1, tier="free",
    )
    db.add(pick)
    db.flush()
    db.add(Settlement(
        pick_id=pick.id, hit=hit, closing_price=1.9, clv=clv, profit_units=1.0 if hit else -1.0,
        settled_at=KICKOFF + timedelta(hours=2),
    ))
    db.flush()
    return pick


def _fill_window(db, n, **kwargs):
    for _ in range(n):
        _settled_pick(db, **kwargs)


def _fill_calibrated_window(db, n, hit_rate, clv):
    """n picks whose model_prob matches the actual hit rate -- isolates a CLV breach from a
    calibration breach, since mean_predicted == actual_hit_rate makes calibration_gap exactly 0."""
    n_hits = round(n * hit_rate)
    _fill_window(db, n_hits, model_prob=hit_rate, hit=True, clv=clv)
    _fill_window(db, n - n_hits, model_prob=hit_rate, hit=False, clv=clv)


def test_skips_when_fewer_settlements_than_the_window(db, monkeypatch):
    monkeypatch.setattr(drift, "ADMIN_ALERT_WEBHOOK", "")
    _fill_window(db, 5, model_prob=0.6, hit=True, clv=0.01)

    report = drift.check_drift(db, sport=SPORT)

    assert "skipped" in report
    assert report["n_settlements"] == 5


def test_no_alert_when_metrics_are_within_thresholds(db, monkeypatch):
    monkeypatch.setattr(drift, "ADMIN_ALERT_WEBHOOK", "")
    # predicted 0.6, 60% hit rate -> calibration gap 0, clv healthy -> no alert
    _fill_window(db, 10, model_prob=0.6, hit=True, clv=0.01)
    _fill_window(db, 10, model_prob=0.6, hit=False, clv=0.01)

    report = drift.check_drift(db, sport=SPORT)

    assert report["alerts"] == []
    assert drift.is_paused(db) is False


def test_alerts_without_pausing_at_the_alert_threshold(db, monkeypatch):
    posted = []
    monkeypatch.setattr(drift, "ADMIN_ALERT_WEBHOOK", "https://example.invalid/webhook")
    monkeypatch.setattr(drift, "post_admin_alert", lambda msg: posted.append(msg))
    # mean clv = -0.03: past the -0.02 alert threshold but not the -0.05 pause threshold;
    # predicted probability matches the actual hit rate, so calibration stays clean.
    _fill_calibrated_window(db, 20, hit_rate=0.6, clv=-0.03)

    report = drift.check_drift(db, sport=SPORT)

    assert any(a["metric"] == "clv" and a["action"] == "alerted" for a in report["alerts"])
    assert drift.is_paused(db) is False
    assert db.query(drift.DriftAlert).count() == 1
    assert len(posted) == 1


def test_auto_pauses_at_the_pause_threshold(db, monkeypatch):
    posted = []
    monkeypatch.setattr(drift, "ADMIN_ALERT_WEBHOOK", "https://example.invalid/webhook")
    monkeypatch.setattr(drift, "post_admin_alert", lambda msg: posted.append(msg))
    _fill_calibrated_window(db, 20, hit_rate=0.6, clv=-0.06)

    report = drift.check_drift(db, sport=SPORT)

    assert any(a["metric"] == "clv" and a["action"] == "paused" for a in report["alerts"])
    assert drift.is_paused(db) is True
    # one post for the metric breach itself, plus one for the auto-pause broadcast
    assert len(posted) == 2


def test_calibration_gap_breach_also_triggers(db, monkeypatch):
    monkeypatch.setattr(drift, "ADMIN_ALERT_WEBHOOK", "")
    # predicted 0.9 every time but only hits half the time -> big calibration gap, clv fine
    _fill_window(db, 10, model_prob=0.9, hit=True, clv=0.01)
    _fill_window(db, 10, model_prob=0.9, hit=False, clv=0.01)

    report = drift.check_drift(db, sport=SPORT)

    assert any(a["metric"] == "calibration" for a in report["alerts"])


def test_set_paused_and_is_paused_round_trip(db):
    assert drift.is_paused(db) is False
    drift._set_paused(db, True, reason="test")
    assert drift.is_paused(db) is True
    drift._set_paused(db, False, reason="test resume")
    assert drift.is_paused(db) is False


def test_post_admin_alert_is_a_noop_without_a_webhook(monkeypatch):
    monkeypatch.setattr(drift, "ADMIN_ALERT_WEBHOOK", "")
    drift.post_admin_alert("should not raise")  # no webhook configured -- logs and returns


def test_post_admin_alert_posts_json_to_the_webhook(monkeypatch):
    calls = []

    class _Resp:
        status_code = 204

    def fake_post(url, json, timeout):
        calls.append((url, json, timeout))
        return _Resp()

    monkeypatch.setattr(drift, "ADMIN_ALERT_WEBHOOK", "https://example.invalid/webhook")
    monkeypatch.setattr(drift.requests, "post", fake_post)

    drift.post_admin_alert("hello")

    assert len(calls) == 1
    assert calls[0][0] == "https://example.invalid/webhook"
    assert calls[0][1] == {"content": "hello"}
