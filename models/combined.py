"""Combines every match-winner model this phase has into ONE final probability set, instead of
leaving the Poisson+Dixon-Coles+Elo+form ensemble and the logistic-regression baseline as two
different, competing numbers for the same market. This is what "match winner" means everywhere
outside Phase 2's own model-vs-model comparison (which still runs each baseline separately, so we
can honestly tell whether combining them helps) -- Discord's `/match` command and the predicted
betslip (Phase 5) show this single blended number, never either model alone.

Combination is a plain equal-weighted average of each model's own (home, draw, away), renormalized
to sum to 1 -- not a second hand-tuned parameter. A data-driven weighting (e.g. inverse validation
log loss per model) is a legitimate next step, but that is its own fit-then-grade-on-held-out-data
exercise, the same discipline CALIBRATION_ALPHA goes through; skipping it here avoids quietly
introducing exactly the kind of untested constant PLAN.md warns against.
"""
from __future__ import annotations


def combine_1x2(*predictions: tuple[float, float, float]) -> tuple[float, float, float]:
    """Equal-weighted average of two or more models' own (home_win, draw, away_win), renormalized
    so the result still sums to 1 even if an input was already slightly off due to float error."""
    if not predictions:
        raise ValueError("combine_1x2 needs at least one prediction")
    h = sum(p[0] for p in predictions)
    d = sum(p[1] for p in predictions)
    a = sum(p[2] for p in predictions)
    total = h + d + a
    return h / total, d / total, a / total
