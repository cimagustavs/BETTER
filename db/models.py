"""SQLAlchemy ORM models for the analytics system.

Design notes (see PLAN.md section 2 for the rationale):
- `raw_snapshots` keeps the untouched API/scrape response so reprocessing never needs a re-fetch
  if parsing logic improves later.
- `odds_history` is append-only and is the whole closing-line-value (CLV) backbone: every price
  observed, with a timestamp, never overwritten.
- `team_stats` / `fighter_stats` are point-in-time feature snapshots keyed by `as_of`, so a
  backtest can never accidentally read a feature computed from information that didn't exist yet.
- `picks` carries a uniqueness constraint on (sport, event_id, market) so a restart can't
  silently double-post — replacing the old in-memory `posted_signals` set.
"""
from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Sport(str, enum.Enum):
    FOOTBALL = "football"
    UFC = "ufc"


class ModelStatus(str, enum.Enum):
    SHADOW = "shadow"       # trained, backtested, not yet serving picks
    CHAMPION = "champion"   # currently serving picks
    RETIRED = "retired"     # superseded or rolled back


# ---------------------------------------------------------------------------
# Raw / ingestion layer
# ---------------------------------------------------------------------------

class RawSnapshot(Base):
    """Untouched response from a source, kept so parsing can be redone without a re-fetch."""

    __tablename__ = "raw_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(64), index=True)       # "odds_api", "football_data", "api_football", "ufcstats"
    sport: Mapped[str] = mapped_column(String(16), index=True)
    endpoint: Mapped[str] = mapped_column(String(255))                 # e.g. "/v4/sports/soccer_epl/odds"
    params: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    payload: Mapped[dict] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    __table_args__ = (
        Index("ix_raw_snapshots_source_fetched", "source", "fetched_at"),
    )


class OddsHistory(Base):
    """Append-only price observations. Never updated in place -- this is the CLV backbone."""

    __tablename__ = "odds_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sport: Mapped[str] = mapped_column(String(16), index=True)
    event_id: Mapped[str] = mapped_column(String(128), index=True)
    bookmaker: Mapped[str] = mapped_column(String(64))
    market: Mapped[str] = mapped_column(String(32))         # "h2h", "totals", etc.
    outcome: Mapped[str] = mapped_column(String(128))        # team name / "Draw" / "Over 2.5"
    price: Mapped[float] = mapped_column(Float)              # decimal odds
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    __table_args__ = (
        Index("ix_odds_history_event_observed", "event_id", "observed_at"),
    )


# ---------------------------------------------------------------------------
# Cleaned fixtures / results
# ---------------------------------------------------------------------------

class Fixture(Base):
    __tablename__ = "fixtures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sport: Mapped[str] = mapped_column(String(16), index=True)
    source: Mapped[str] = mapped_column(String(64))
    source_event_id: Mapped[str] = mapped_column(String(128), index=True)
    competition_code: Mapped[str] = mapped_column(String(16), index=True)
    competition_name: Mapped[str] = mapped_column(String(128))
    home_name: Mapped[str] = mapped_column(String(128))
    away_name: Mapped[str] = mapped_column(String(128))
    kickoff_utc: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    status: Mapped[str] = mapped_column(String(32), default="SCHEDULED")  # SCHEDULED/FINISHED/POSTPONED
    neutral_venue: Mapped[bool] = mapped_column(Boolean, default=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("source", "source_event_id", name="uq_fixture_source_event"),
    )


class Result(Base):
    __tablename__ = "results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), unique=True)
    home_score: Mapped[int] = mapped_column(Integer)
    away_score: Mapped[int] = mapped_column(Integer)
    settled_on_regular_time: Mapped[bool] = mapped_column(Boolean, default=True)  # ET/pens stripped for betting settlement
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Corner counts (added 2026-12-08, models/baselines/football_corners.py): nullable because
    # every match ingested before ingestion/api_football.py started fetching fixture statistics
    # has no corner data and never will -- there's nothing to backfill, same reason odds_history's
    # CLV is only ever populated going forward, not retroactively (see PLAN.md).
    home_corners: Mapped[int | None] = mapped_column(Integer, nullable=True)
    away_corners: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Card counts (added 2026-12-08, models/baselines/football_cards.py): yellow + red summed per
    # team, same nullable/forward-only discipline as corners above -- ingestion/api_football.py's
    # _store_cards is the only writer.
    home_cards: Mapped[int | None] = mapped_column(Integer, nullable=True)
    away_cards: Mapped[int | None] = mapped_column(Integer, nullable=True)

    fixture: Mapped["Fixture"] = relationship()


class Lineup(Base):
    """Per-player lineup/injury flags for a fixture (API-Football)."""

    __tablename__ = "lineups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_id: Mapped[int] = mapped_column(ForeignKey("fixtures.id"), index=True)
    team_name: Mapped[str] = mapped_column(String(128))
    player_name: Mapped[str] = mapped_column(String(128))
    position: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16))  # "starting", "bench", "injured", "doubtful"
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ---------------------------------------------------------------------------
# Point-in-time feature snapshots
# ---------------------------------------------------------------------------

class TeamStats(Base):
    """Recency-weighted ratings for one team, as of a specific date. Never overwritten --
    a new `as_of` row is inserted each time stats are recomputed, so backtests can select the
    row that was true at the time, never a value computed from future matches."""

    __tablename__ = "team_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    competition_code: Mapped[str] = mapped_column(String(16), index=True)
    team_name: Mapped[str] = mapped_column(String(128), index=True)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    elo: Mapped[float] = mapped_column(Float)
    home_attack: Mapped[float] = mapped_column(Float)
    home_defense: Mapped[float] = mapped_column(Float)
    away_attack: Mapped[float] = mapped_column(Float)
    away_defense: Mapped[float] = mapped_column(Float)
    form_ppg: Mapped[float] = mapped_column(Float)
    rest_days: Mapped[float | None] = mapped_column(Float, nullable=True)
    games_played: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        Index("ix_team_stats_team_asof", "team_name", "as_of"),
    )


class FighterStats(Base):
    __tablename__ = "fighter_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    fighter_name: Mapped[str] = mapped_column(String(128), index=True)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    weight_class: Mapped[str] = mapped_column(String(32))
    elo: Mapped[float] = mapped_column(Float)
    striking_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    grappling_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    reach_cm: Mapped[float | None] = mapped_column(Float, nullable=True)
    age_years: Mapped[float | None] = mapped_column(Float, nullable=True)
    days_since_last_fight: Mapped[float | None] = mapped_column(Float, nullable=True)
    finish_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    fights_counted: Mapped[int] = mapped_column(Integer)

    __table_args__ = (
        Index("ix_fighter_stats_name_asof", "fighter_name", "as_of"),
    )


# ---------------------------------------------------------------------------
# Picks / settlement / EV
# ---------------------------------------------------------------------------

class Pick(Base):
    __tablename__ = "picks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sport: Mapped[str] = mapped_column(String(16), index=True)
    event_id: Mapped[str] = mapped_column(String(128), index=True)
    market: Mapped[str] = mapped_column(String(64))
    model_id: Mapped[int | None] = mapped_column(ForeignKey("models.id"), nullable=True)
    model_prob: Mapped[float] = mapped_column(Float)
    book_price: Mapped[float] = mapped_column(Float)
    book_name: Mapped[str] = mapped_column(String(64))
    edge: Mapped[float] = mapped_column(Float)
    kelly_stake: Mapped[float] = mapped_column(Float)
    tier: Mapped[str] = mapped_column(String(16))  # "free", "silver", "gold"
    posted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    discord_message_id: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (
        UniqueConstraint("sport", "event_id", "market", name="uq_pick_sport_event_market"),
    )


class Settlement(Base):
    __tablename__ = "settlements"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pick_id: Mapped[int] = mapped_column(ForeignKey("picks.id"), unique=True)
    hit: Mapped[bool] = mapped_column(Boolean)
    closing_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    clv: Mapped[float | None] = mapped_column(Float, nullable=True)  # (closing_implied - book_implied), None if no closing line captured
    profit_units: Mapped[float] = mapped_column(Float)
    settled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    pick: Mapped["Pick"] = relationship()


# ---------------------------------------------------------------------------
# Model registry / self-learning loop
# ---------------------------------------------------------------------------

class MLModel(Base):
    """`models` is a reserved-ish name to collide with less in raw SQL; the Python class is
    MLModel but the table stays `models` per the PLAN.md schema sketch."""

    __tablename__ = "models"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sport: Mapped[str] = mapped_column(String(16), index=True)
    family: Mapped[str] = mapped_column(String(32))  # "poisson_elo", "logreg", "mlp", "seq"
    # Which competition this model was trained/retrained against (e.g. "PL", "PD") -- NULL for a
    # sport with no competition dimension (UFC has no per-league registry split today). Added
    # 2026-12-08 so each football competition can hold its own CHAMPION instead of one global
    # champion per (sport, family); see models/registry.py's module docstring.
    competition_code: Mapped[str | None] = mapped_column(String(16), nullable=True, index=True)
    version: Mapped[str] = mapped_column(String(32))
    trained_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    train_window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    train_window_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metrics: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # log_loss, brier, roi, clv, ...
    status: Mapped[str] = mapped_column(String(16), default=ModelStatus.SHADOW.value)
    artifact_path: Mapped[str | None] = mapped_column(String(255), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "sport", "family", "competition_code", "version",
            name="uq_model_sport_family_competition_version",
        ),
    )


class RetrainRun(Base):
    __tablename__ = "retrain_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("models.id"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    promoted: Mapped[bool] = mapped_column(Boolean, default=False)


class DriftAlert(Base):
    __tablename__ = "drift_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    metric: Mapped[str] = mapped_column(String(32))  # "calibration", "clv"
    value: Mapped[float] = mapped_column(Float)
    threshold: Mapped[float] = mapped_column(Float)
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    action_taken: Mapped[str | None] = mapped_column(String(64), nullable=True)  # "alerted", "paused"


class Config(Base):
    """Admin-tunable knobs (edge/stake bounds, pause flags). Key/value so the bot's admin
    commands can read/write without a migration for every new tunable."""

    __tablename__ = "config"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class Bankroll(Base):
    __tablename__ = "bankroll"

    user_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    balance: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class BankrollLedger(Base):
    __tablename__ = "bankroll_ledger"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("bankroll.user_id"), index=True)
    delta: Mapped[float] = mapped_column(Float)
    reason: Mapped[str] = mapped_column(String(128))
    pick_id: Mapped[int | None] = mapped_column(ForeignKey("picks.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
