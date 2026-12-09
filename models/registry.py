"""Model registry: versioning, champion/challenger status, rollback. One row per
(sport, family, competition_code, version) in `models` (db.models.MLModel); at most one CHAMPION
per (sport, family, competition_code) at a time -- everything else is SHADOW (not yet promoted) or
RETIRED (superseded, or demoted on rollback).

`competition_code` (added 2026-12-08, per your "I want every big league to be posted" request) is
what makes two competitions' champions independent: before this, `get_champion`/`promote` were
keyed only on (sport, family), so retraining a second competition would have silently clobbered
whichever competition's champion happened to be sitting in that global slot. Pass `None` for a
sport with no competition dimension (UFC today) -- a NULL-keyed champion behaves exactly as the
old global one did.

This is the one place that knows what "the live model" means for a given sport+family(+competition):
every caller -- the retrain job (scheduler/retrain.py), the promotion gate (backtest/promotion.py),
and the live picks pipeline (models/live.py, scheduler/picks.py) -- reads/writes through here
instead of querying `MLModel` directly.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import MLModel, ModelStatus


def register_model(
    db: Session, *, sport: str, family: str, version: str, metrics: dict,
    competition_code: str | None = None,
    train_window_start: datetime | None = None, train_window_end: datetime | None = None,
    artifact_path: str | None = None,
) -> MLModel:
    """Inserts a new SHADOW model row. Never auto-promotes -- that's the promotion gate's job
    (backtest/promotion.py via scheduler/retrain.py), so a model is only ever live because it won
    a comparison, not because it was just trained."""
    model = MLModel(
        sport=sport, family=family, competition_code=competition_code, version=version, metrics=metrics,
        train_window_start=train_window_start, train_window_end=train_window_end,
        artifact_path=artifact_path, status=ModelStatus.SHADOW.value,
    )
    db.add(model)
    db.flush()
    return model


def get_champion(db: Session, sport: str, family: str, competition_code: str | None = None) -> MLModel | None:
    return db.execute(
        select(MLModel).where(
            MLModel.sport == sport, MLModel.family == family,
            MLModel.competition_code == competition_code,
            MLModel.status == ModelStatus.CHAMPION.value,
        )
    ).scalar_one_or_none()


def promote(db: Session, model: MLModel) -> None:
    """Makes `model` the champion for its (sport, family, competition_code), retiring whatever
    previously held that exact slot (if anything) -- a different competition's champion for the
    same (sport, family) is untouched."""
    current = get_champion(db, model.sport, model.family, model.competition_code)
    if current is not None and current.id != model.id:
        current.status = ModelStatus.RETIRED.value
    model.status = ModelStatus.CHAMPION.value
    db.flush()


def retire(db: Session, model: MLModel) -> None:
    model.status = ModelStatus.RETIRED.value
    db.flush()


def rollback(db: Session, sport: str, family: str, competition_code: str | None = None) -> MLModel | None:
    """One-command rollback (PLAN.md): demotes the current champion and promotes whichever
    RETIRED model for the same (sport, family, competition_code) was trained most recently before
    it. Returns the newly-promoted model, or None if there's no champion or nothing to roll back
    to -- the caller (an admin command, in Phase 5) must treat None as "nothing changed," not an
    error to retry."""
    current = get_champion(db, sport, family, competition_code)
    if current is None:
        return None
    previous = db.execute(
        select(MLModel)
        .where(
            MLModel.sport == sport, MLModel.family == family,
            MLModel.competition_code == competition_code,
            MLModel.status == ModelStatus.RETIRED.value, MLModel.trained_at < current.trained_at,
        )
        .order_by(MLModel.trained_at.desc())
    ).scalars().first()
    if previous is None:
        return None
    current.status = ModelStatus.RETIRED.value
    previous.status = ModelStatus.CHAMPION.value
    db.flush()
    return previous
