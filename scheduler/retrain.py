"""Phase 4: "scheduled retrain" + "champion/challenger" from the self-learning-loop diagram.
Each tracked baseline family is refit on everything ingested so far; the fresh fit (challenger) is
compared to whatever is currently CHAMPION for that (sport, family) on a held-out recent window of
real matches, using the champion's FROZEN parameters (not a re-run of the champion's own fit) --
that's what makes it a real "did retraining actually help" comparison rather than two calls to the
same deterministic function (see football_poisson_elo.evaluate_recent / football_logreg's
fit+predict_recent). A challenger that loses is logged and discarded (`RetrainRun.promoted =
False`), never silently applied; the champion only changes when something beats it.

The deep MLP (Phase 3) is deliberately NOT wired into this automatic loop: Phase 3's own honest
result was "it needs more data, not more retraining" (log loss 2.46 vs 1.13 on the same thin
sample, see PLAN.md). Retraining it weekly on the same small dataset wouldn't change that
conclusion -- doing so automatically would just burn CPU on a result that's already known. Add it
here once there's materially more ingested history.

Every tracked competition now gets its own independent champion per family (added 2026-12-08, per
your "I want every big league to be posted" request): `models/registry.py`'s `MLModel` has a real
`competition_code` column, so `scheduler/jobs.py`'s weekly retrain tick calls
`retrain_football(db, competition_code=code)` once per competition in `scheduler.picks`'s
`TRACKED_COMPETITION_CODES`, not just Premier League. Nothing here forces a result for a
competition that isn't ready yet: `load_finished_matches` returning too little history still flows
into the same walk-forward/fit functions as before, which already fail safe (too few rows ->
`football_logreg.fit` returns None -> discarded, same as always) -- a competition with thin
history simply keeps losing its own promotion gate or never getting a first challenger promoted,
exactly the same honest gate every competition already goes through, now applied per-competition
instead of once globally.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backtest.promotion import challenger_vs_champion
from db.models import RetrainRun, Sport
from features.pointintime import load_finished_matches
from models import registry
from models.baselines import football_logreg, football_poisson_elo
from logging_setup import get_logger

logger = get_logger(__name__)

RECENT_WINDOW_MATCHES = 20  # the "held-out recent window" the promotion gate scores on
WARMUP = 40
STATE_DIR = os.environ.get("STATE_DIR", "/data")
ARTIFACT_DIR = os.path.join(STATE_DIR, "model_artifacts")
PRIMARY_COMPETITION_CODE = "PL"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _version_tag() -> str:
    # microsecond precision: two retrains of the same family seconds (or less) apart -- a test,
    # an on-demand admin retrain fired right after the scheduled one -- must never collide on
    # the (sport, family, version) uniqueness constraint.
    return _utcnow().strftime("%Y%m%dT%H%M%S%f")


def _finish(db: Session, run: RetrainRun, *, promoted: bool, result: str) -> RetrainRun:
    run.promoted = promoted
    run.result = result
    run.finished_at = _utcnow()
    db.flush()
    return run


def _apply_gate(db: Session, challenger, run: RetrainRun, gate: dict) -> RetrainRun:
    challenger.metrics = {**(challenger.metrics or {}), "promotion_gate": gate}
    if gate["challenger_wins"]:
        registry.promote(db, challenger)
        return _finish(
            db, run, promoted=True,
            result=(
                f"challenger log_loss={gate['challenger_log_loss']:.3f} beats champion "
                f"log_loss={gate['champion_log_loss']:.3f} on last {gate['n']} matches -- promoted"
            ),
        )
    registry.retire(db, challenger)
    reason = gate["reason"] or (
        f"challenger log_loss={gate['challenger_log_loss']:.3f} vs "
        f"champion log_loss={gate['champion_log_loss']:.3f} on last {gate['n']} matches"
    )
    return _finish(db, run, promoted=False, result=f"challenger did not beat champion -- {reason} -- discarded")


def retrain_poisson_elo(db: Session, competition_code: str = PRIMARY_COMPETITION_CODE) -> RetrainRun:
    sport, family = Sport.FOOTBALL.value, "poisson_elo_form"
    matches = load_finished_matches(db, competition_code)
    challenger_rows, fitted_alpha = football_poisson_elo.walk_forward(matches, warmup=WARMUP)

    champion = registry.get_champion(db, sport, family, competition_code)
    challenger = registry.register_model(
        db, sport=sport, family=family, competition_code=competition_code, version=_version_tag(),
        metrics={"calibration_alpha": fitted_alpha},
        train_window_start=matches[0].date if matches else None,
        train_window_end=matches[-1].date if matches else None,
    )
    run = RetrainRun(model_id=challenger.id, started_at=_utcnow())
    db.add(run)
    db.flush()

    if champion is None:
        registry.promote(db, challenger)
        return _finish(db, run, promoted=True, result="no prior champion for this family -- promoted unconditionally")

    champion_alpha = (champion.metrics or {}).get("calibration_alpha", football_poisson_elo.DEFAULT_CALIBRATION_ALPHA)
    champion_rows = football_poisson_elo.evaluate_recent(matches, champion_alpha, RECENT_WINDOW_MATCHES, warmup=WARMUP)
    gate = challenger_vs_champion(champion_rows, challenger_rows, RECENT_WINDOW_MATCHES)
    return _apply_gate(db, challenger, run, gate)


def retrain_logreg(db: Session, competition_code: str = PRIMARY_COMPETITION_CODE) -> RetrainRun:
    sport, family = Sport.FOOTBALL.value, "logreg"
    matches = load_finished_matches(db, competition_code)
    fitted = football_logreg.fit(matches)
    version = _version_tag()

    if fitted is None:
        challenger = registry.register_model(
            db, sport=sport, family=family, competition_code=competition_code, version=version, metrics={},
        )
        run = RetrainRun(model_id=challenger.id, started_at=_utcnow())
        db.add(run)
        registry.retire(db, challenger)
        return _finish(db, run, promoted=False, result="not enough leakage-safe training rows to fit yet -- discarded")

    artifact_path = os.path.join(ARTIFACT_DIR, f"logreg_{competition_code}_{version}.pkl")
    football_logreg.save(fitted, artifact_path)
    challenger_rows = football_logreg.predict_recent(matches, fitted, RECENT_WINDOW_MATCHES)

    champion = registry.get_champion(db, sport, family, competition_code)
    challenger = registry.register_model(
        db, sport=sport, family=family, competition_code=competition_code, version=version, metrics={},
        train_window_start=matches[0].date if matches else None,
        train_window_end=matches[-1].date if matches else None, artifact_path=artifact_path,
    )
    run = RetrainRun(model_id=challenger.id, started_at=_utcnow())
    db.add(run)
    db.flush()

    if champion is None or not champion.artifact_path:
        registry.promote(db, challenger)
        return _finish(
            db, run, promoted=True,
            result="no prior champion (with a usable artifact) for this family -- promoted unconditionally",
        )

    champion_fitted = football_logreg.load(champion.artifact_path)
    if champion_fitted is None:
        logger.warning(
            "champion artifact missing on disk -- promoting challenger unconditionally",
            extra={"fields": {"champion_id": champion.id, "artifact_path": champion.artifact_path}},
        )
        registry.promote(db, challenger)
        return _finish(db, run, promoted=True, result="champion artifact file missing on disk -- promoted unconditionally")

    champion_rows = football_logreg.predict_recent(matches, champion_fitted, RECENT_WINDOW_MATCHES)
    gate = challenger_vs_champion(champion_rows, challenger_rows, RECENT_WINDOW_MATCHES)
    return _apply_gate(db, challenger, run, gate)


def retrain_football(db: Session, competition_code: str = PRIMARY_COMPETITION_CODE) -> list[RetrainRun]:
    """Runs every tracked football baseline family's retrain + promotion-gate tick for ONE
    competition. Called weekly, once per competition in `scheduler.picks.TRACKED_COMPETITION_CODES`
    (scheduler/jobs.py's `weekly_retrain_tick`), and available for an on-demand admin trigger once
    Phase 5's `/admin` command exists."""
    runs = [retrain_poisson_elo(db, competition_code), retrain_logreg(db, competition_code)]
    db.commit()
    return runs
