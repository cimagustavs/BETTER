"""Reads admin-tunable knobs out of the `Config` key/value table (db.models.Config) --
shared so every consumer (monitoring/drift.py, scheduler/picks.py, and Phase 5's admin commands
once they exist) reads the same values the same way, instead of each re-implementing its own
"parse this row's string value, or fall back to a hardcoded default" logic slightly differently.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from db.models import Config


def get_float(db: Session, key: str, default: float) -> float:
    row = db.get(Config, key)
    if row is None:
        return default
    try:
        return float(row.value)
    except (TypeError, ValueError):
        return default


def get_int(db: Session, key: str, default: int) -> int:
    return int(get_float(db, key, default))


def set_value(db: Session, key: str, value: str, updated_by: str) -> None:
    row = db.get(Config, key)
    if row is None:
        db.add(Config(key=key, value=value, updated_by=updated_by))
    else:
        row.value = value
        row.updated_by = updated_by
    db.flush()
