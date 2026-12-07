"""Model registry: versioning, champion/challenger status, rollback. One row per
(sport, family, version) in `models` (db.models.MLModel); at most one CHAMPION per (sport, family)
at a time -- everything else is SHADOW (not yet promoted) or RETIRED (superseded, or demoted on
rollback).

This is the one place that knows what "the live model" means for a given sport+family: every
caller -- the retrain job (scheduler/retrain.py), the promotion gate (backtest/promotion.py), and
eventually Phase 5's live picks pipeline -- reads/writes through here instead of querying
`MLModel` directly.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from db.models import MLModel, ModelStatus


def register_model(
    db: Session, *, sport: str, family: str, version: str, metrics: dict,
    train_window_start: datetime | None = None, train_window_end: datetime | None = None,
    artifact_path: str | None = None,
) -> MLModel:
    """Inserts a new SHADOW model row. Never auto-promotes -- that's the promotion gate's job
    (backtest/promotion.py via scheduler/retrain.py), so a model is only ever live because it won
    a comparison, not because it was just trained."""
    model = MLModel(
        sport=sport, family=family, version=version, metrics=metrics,
        train_window_start=train_window_start, train_window_end=train_window_end,
        artifact_path=artifact_path, status=ModelStatus.SHADOW.value,
    )
    db.add(model)
    db.flush()
    return model


def get_champion(db: Session, sport: str, family: str) -> MLModel | None:
    return db.execute(
        select(MLModel).where(
            MLModel.sport == sport, MLModel.family == family,
            MLModel.status == ModelStatus.CHAMPION.value,
        )
    ).scalar_one_or_none()


def promote(db: Session, model: MLModel) -> None:
    """Makes `model` the champion for its (sport, family), retiring whatever previously held
    that slot (if anything)."""
    current = get_champion(db, model.sport, model.family)
    if current is not None and current.id != model.id:
        current.status = ModelStatus.RETIRED.value
    model.status = ModelStatus.CHAMPION.value
    db.flush()


def retire(db: Session, model: MLModel) -> None:
    model.status = ModelStatus.RETIRED.value
    db.flush()


def rollback(db: Session, sport: str, family: str) -> MLModel | None:
    """One-command rollback (PLAN.md): demotes the current champion and promotes whichever
    RETIRED model for the same (sport, family) was trained most recently before it. Returns the
    newly-promoted model, or None if there's no champion or nothing to roll back to -- the caller
    (an admin command, in Phase 5) must treat None as "nothing changed," not an error to retry."""
    current = get_champion(db, sport, family)
    if current is None:
        return None
    previous = db.execute(
        select(MLModel)
        .where(
            MLModel.sport == sport, MLModel.family == family,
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
