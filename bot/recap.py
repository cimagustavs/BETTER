"""Phase 5's "Weekly recap" box: a real cumulative P/L chart from `Settlement` rows, not a
hand-drawn mock. Chart math/data (this module) is kept separate from sending it to Discord
(`bot/client.py`) so the numbers and the image can be tested without a live gateway connection.
Uses the non-interactive "Agg" backend -- this process never opens a window.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402 -- backend must be set before this import
from sqlalchemy.orm import Session

from db.models import Pick, Settlement

DEFAULT_WINDOW_DAYS = 7


@dataclass(frozen=True)
class RecapStats:
    n_settled: int          # settled in the past window_days
    n_wins: int              # of those
    week_profit_units: float  # profit in the past window_days only
    all_time_profit_units: float  # running total across every settlement up to as_of
    hit_rate: float | None   # None when nothing settled in the window -- not 0.0, which would lie


def _settlements_up_to(db: Session, sport: str, as_of: datetime) -> list[Settlement]:
    return (
        db.query(Settlement)
        .join(Pick, Pick.id == Settlement.pick_id)
        .filter(Pick.sport == sport, Settlement.settled_at <= as_of)
        .order_by(Settlement.settled_at.asc())
        .all()
    )


def build_recap(
    db: Session, sport: str = "football", as_of: datetime | None = None,
    window_days: int = DEFAULT_WINDOW_DAYS,
) -> tuple[RecapStats, list[tuple[datetime, float]]]:
    """(stats, cumulative_series). `cumulative_series` is (settled_at, running_total_profit_units)
    for every settlement up to `as_of` -- the data the chart renders. `stats` reports the most
    recent `window_days` separately from the all-time total: "this week" and "ever" answer
    different questions, and conflating them would misrepresent a long cold streak as a one-week
    loss or vice versa."""
    as_of = as_of or datetime.now(timezone.utc)
    settlements = _settlements_up_to(db, sport, as_of)

    series: list[tuple[datetime, float]] = []
    running = 0.0
    for s in settlements:
        running += s.profit_units
        series.append((s.settled_at, running))

    window_start = as_of - timedelta(days=window_days)
    week = [s for s in settlements if s.settled_at >= window_start]
    n_wins = sum(1 for s in week if s.hit)

    stats = RecapStats(
        n_settled=len(week), n_wins=n_wins,
        week_profit_units=sum(s.profit_units for s in week),
        all_time_profit_units=running,
        hit_rate=(n_wins / len(week)) if week else None,
    )
    return stats, series


def render_chart(series: list[tuple[datetime, float]], path: str) -> None:
    """Writes a cumulative P/L line chart to `path` as a PNG. An empty series still renders a
    labeled blank chart rather than crashing or silently skipping the image."""
    fig, ax = plt.subplots(figsize=(8, 4))
    if series:
        dates = [d for d, _ in series]
        values = [v for _, v in series]
        color = "#2ECC71" if values[-1] >= 0 else "#E74C3C"
        ax.plot(dates, values, marker="o", markersize=3, color=color)
        ax.axhline(0, color="#95A5A6", linewidth=1, linestyle="--")
        fig.autofmt_xdate()
    else:
        ax.text(0.5, 0.5, "No settled picks yet", ha="center", va="center", transform=ax.transAxes)
    ax.set_title("Cumulative P/L (flat-stake units)")
    ax.set_ylabel("Profit (units)")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
