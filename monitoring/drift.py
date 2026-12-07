"""Phase 4's "Drift monitor" box: periodically checks recent REAL settled-pick performance (not a
backtest) against admin-configured thresholds, raises a `DriftAlert` and posts to an admin Discord
webhook when a threshold is breached, and past a harder "auto-pause" threshold flips a `Config`
flag the picks pipeline is expected to check before posting anything new (Phase 5 wires that check
in; this module owns the flag, not the posting pipeline).

Two metrics, both computed over the most recent `drift_window_picks` settled picks for a sport:
mean CLV (only picks where CLV was actually captured -- see scheduler/settlement.py) and a live
calibration gap (|mean predicted probability - actual hit rate|, the same idea as
backtest/metrics.py's calibration_table but on real settlements instead of a backtest). Thresholds
and the window size are admin-tunable via `Config`, not hardcoded, in the spirit of PLAN.md's
"self-tuned edge/stake bounded by admin-set config limits" -- though what's tuned here is the
drift *thresholds*, not edge/stake sizing itself; that tuning is still open work.
"""
from __future__ import annotations

import os

import requests
from sqlalchemy.orm import Session

from db.models import Config, DriftAlert, Pick, Settlement
from logging_setup import get_logger

logger = get_logger(__name__)

ADMIN_ALERT_WEBHOOK = os.environ.get("ADMIN_ALERT_WEBHOOK", "")

DEFAULT_DRIFT_WINDOW_PICKS = 20
DEFAULT_CLV_ALERT_THRESHOLD = -0.02    # mean CLV below this (losing ~2%+ to the closing line) alerts
DEFAULT_CLV_PAUSE_THRESHOLD = -0.05    # below this, auto-pause
DEFAULT_CALIBRATION_ALERT_GAP = 0.15   # |predicted - actual hit rate| above this alerts
DEFAULT_CALIBRATION_PAUSE_GAP = 0.25   # above this, auto-pause

PAUSE_CONFIG_KEY = "picks_paused"


def _config_float(db: Session, key: str, default: float) -> float:
    row = db.get(Config, key)
    if row is None:
        return default
    try:
        return float(row.value)
    except (TypeError, ValueError):
        return default


def _config_int(db: Session, key: str, default: int) -> int:
    return int(_config_float(db, key, default))


def is_paused(db: Session) -> bool:
    row = db.get(Config, PAUSE_CONFIG_KEY)
    return row is not None and row.value.lower() == "true"


def _set_paused(db: Session, paused: bool, reason: str) -> None:
    row = db.get(Config, PAUSE_CONFIG_KEY)
    if row is None:
        db.add(Config(key=PAUSE_CONFIG_KEY, value=str(paused), updated_by="drift_monitor"))
    else:
        row.value = str(paused)
        row.updated_by = "drift_monitor"
    db.flush()
    logger.info("picks_paused flag set", extra={"fields": {"paused": paused, "reason": reason}})


def post_admin_alert(message: str) -> None:
    if not ADMIN_ALERT_WEBHOOK:
        logger.warning("ADMIN_ALERT_WEBHOOK not set -- drift alert not posted", extra={"fields": {"message": message}})
        return
    try:
        resp = requests.post(ADMIN_ALERT_WEBHOOK, json={"content": message}, timeout=10)
        if resp.status_code not in (200, 204):
            logger.warning("admin alert post failed", extra={"fields": {"status": resp.status_code}})
    except requests.RequestException:
        logger.exception("admin alert post raised")


def _recent_settlements(db: Session, sport: str, window: int) -> list[Settlement]:
    return (
        db.query(Settlement)
        .join(Pick, Pick.id == Settlement.pick_id)
        .filter(Pick.sport == sport)
        .order_by(Settlement.settled_at.desc())
        .limit(window)
        .all()
    )


def _raise_alert(db: Session, metric: str, value: float, threshold: float, action: str, report: dict) -> None:
    db.add(DriftAlert(metric=metric, value=value, threshold=threshold, action_taken=action))
    report["alerts"].append({"metric": metric, "value": value, "threshold": threshold, "action": action})
    if action == "alerted":
        post_admin_alert(f"⚠️ Drift warning: {metric}={value:.3f} past alert threshold {threshold:.3f}")
    elif action == "paused":
        post_admin_alert(f"\U0001f6a8 Drift breach: {metric}={value:.3f} past pause threshold {threshold:.3f}")


def check_drift(db: Session, sport: str = "football") -> dict:
    """One drift-monitor tick. Returns a report dict even when nothing is wrong -- the scheduler
    job logs it either way so "checked, all clear" is visible, not just silence."""
    window = _config_int(db, "drift_window_picks", DEFAULT_DRIFT_WINDOW_PICKS)
    recent = _recent_settlements(db, sport, window)

    report: dict = {"sport": sport, "n_settlements": len(recent), "alerts": []}
    if len(recent) < window:
        report["skipped"] = f"only {len(recent)}/{window} settled picks so far -- too little evidence yet"
        return report

    clv_values = [s.clv for s in recent if s.clv is not None]
    mean_clv = sum(clv_values) / len(clv_values) if clv_values else None

    picks_by_id = {p.id: p for p in db.query(Pick).filter(Pick.id.in_([s.pick_id for s in recent])).all()}
    mean_predicted = sum(picks_by_id[s.pick_id].model_prob for s in recent) / len(recent)
    actual_hit_rate = sum(1 for s in recent if s.hit) / len(recent)
    calibration_gap = abs(mean_predicted - actual_hit_rate)

    report.update({
        "mean_clv": mean_clv, "mean_predicted": mean_predicted,
        "actual_hit_rate": actual_hit_rate, "calibration_gap": calibration_gap,
    })

    clv_alert = _config_float(db, "clv_alert_threshold", DEFAULT_CLV_ALERT_THRESHOLD)
    clv_pause = _config_float(db, "clv_pause_threshold", DEFAULT_CLV_PAUSE_THRESHOLD)
    cal_alert = _config_float(db, "calibration_alert_gap", DEFAULT_CALIBRATION_ALERT_GAP)
    cal_pause = _config_float(db, "calibration_pause_gap", DEFAULT_CALIBRATION_PAUSE_GAP)

    should_pause = False
    if mean_clv is not None and mean_clv <= clv_pause:
        should_pause = True
        _raise_alert(db, "clv", mean_clv, clv_pause, "paused", report)
    elif mean_clv is not None and mean_clv <= clv_alert:
        _raise_alert(db, "clv", mean_clv, clv_alert, "alerted", report)

    if calibration_gap >= cal_pause:
        should_pause = True
        _raise_alert(db, "calibration", calibration_gap, cal_pause, "paused", report)
    elif calibration_gap >= cal_alert:
        _raise_alert(db, "calibration", calibration_gap, cal_alert, "alerted", report)

    if should_pause and not is_paused(db):
        _set_paused(db, True, reason="drift threshold breached")
        post_admin_alert(
            f"\U0001f6a8 Picks auto-paused for {sport}: drift threshold breached "
            f"(mean_clv={mean_clv}, calibration_gap={calibration_gap:.3f}). "
            f"Review /model and /admin resume once Phase 5 ships those commands."
        )

    db.commit()
    return report
