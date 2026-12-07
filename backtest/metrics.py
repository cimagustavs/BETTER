"""Backtest scoring metrics. Model- and market-agnostic: every function takes rows shaped like
a baseline's `walk_forward()` output (`{"markets": {market_name: {label: prob, ...}}, ...}`)
plus an `actual_fn(row) -> label` the caller supplies -- nothing here knows about Poisson, Elo,
or football specifically, so the same functions grade every baseline and, later, the deep model.
"""
from __future__ import annotations

import math
from collections.abc import Callable


def _default_pick(probs: dict[str, float]) -> tuple[str, float]:
    label = max(probs, key=probs.get)
    return label, probs[label]


def log_loss(rows: list[dict], market: str, actual_fn: Callable[[dict], str]) -> float | None:
    """Multiclass/multi-outcome log loss, averaged over rows that actually predicted `market`."""
    total, n = 0.0, 0
    for row in rows:
        probs = row["markets"].get(market)
        if probs is None:
            continue
        p = probs.get(actual_fn(row), 0.0)
        total += -math.log(max(p, 1e-9))
        n += 1
    return total / n if n else None


def brier_score(rows: list[dict], market: str, actual_fn: Callable[[dict], str]) -> float | None:
    """Multiclass Brier score: mean squared error between predicted and one-hot actual, summed
    across the market's outcomes. 0.0 is perfect; for a 3-outcome market, ~0.67 is what a model
    that always predicts 1/3-1/3-1/3 scores against a 1/3-ish-split reality."""
    total, n = 0.0, 0
    for row in rows:
        probs = row["markets"].get(market)
        if probs is None:
            continue
        actual = actual_fn(row)
        total += sum((p - (1.0 if label == actual else 0.0)) ** 2 for label, p in probs.items())
        n += 1
    return total / n if n else None


def calibration_table(
    rows: list[dict], market: str, actual_fn: Callable[[dict], str],
    pick_fn: Callable[[dict], tuple[str, float]] = _default_pick, bucket_width: float = 0.1,
) -> list[dict]:
    """Buckets the model's own top-pick probability for `market` against how often that pick
    actually hit. A well-calibrated model's buckets should sit near the diagonal (a 60% bucket
    hits ~60% of the time) -- systematic over/under-confidence shows up as buckets off the line."""
    buckets: dict[float, list[int]] = {}
    for row in rows:
        probs = row["markets"].get(market)
        if probs is None:
            continue
        label, p = pick_fn(probs)
        entry = buckets.setdefault(round(p / bucket_width) * bucket_width, [0, 0])
        entry[1] += 1
        if label == actual_fn(row):
            entry[0] += 1
    return [
        {"predicted": bucket, "actual_rate": hits / total, "n": total}
        for bucket, (hits, total) in sorted(buckets.items())
    ]


def fair_odds_roi(
    rows: list[dict], market: str, actual_fn: Callable[[dict], str],
    pick_fn: Callable[[dict], tuple[str, float]] = _default_pick,
) -> dict | None:
    """Simulated flat-1-unit staking at the model's OWN fair odds (1 / predicted probability) on
    its top pick per row. This is a calibration sanity check, not a real-money edge claim: a
    well-calibrated model nets ~0% ROI here by construction. A positive number means the picks
    won MORE than the model itself expected (underconfident); negative means overconfident.
    Real edge requires comparing against actual market odds, not the model's own fair price --
    see the backtest report for why that isn't computed yet."""
    n = hits = 0
    profit = 0.0
    for row in rows:
        probs = row["markets"].get(market)
        if probs is None:
            continue
        label, p = pick_fn(probs)
        if p <= 0:
            continue
        hit = label == actual_fn(row)
        n += 1
        hits += 1 if hit else 0
        profit += (1.0 / p - 1.0) if hit else -1.0
    if n == 0:
        return None
    return {"n": n, "hit_rate": hits / n, "profit_units": profit, "roi": profit / n}
