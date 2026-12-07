"""Phase 2 walk-forward backtest runner: loads real ingested results for one competition, runs
both baselines, scores them, and renders an honest report.

What this does NOT compute, and why: PLAN.md calls for ROI/CLV against real market odds, not
just the model's own fair-odds sanity check. That needs each historical fixture's market price
*at the time the pick would have been made* -- i.e. `odds_history` rows dated before kickoff.
`odds_history` only started filling during this same build (Phase 1), so no historical fixture
that's already finished has a captured opening price to compare against; CLV/real-market-ROI can
only be computed prospectively, once picks start being posted and settled (Phase 4). Reporting a
number here would mean fabricating it. `fair_odds_roi()` below is a calibration check against the
model's own prices, not a real-money edge claim -- the difference matters and the report says so.

Both baselines are still scored separately below -- that model-vs-model comparison is the point of
Phase 2 -- but their 1X2 output is ALSO blended into one "combined" row per fixture (see
`_combined_1x2_rows` / `models.combined.combine_1x2`) and scored the same way, so the report says
honestly whether combining actually helps before that becomes the one number anything outside this
backtest (Discord, the betslip) ever shows.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from backtest import metrics
from features.pointintime import load_finished_matches
from models.baselines import football_logreg, football_poisson_elo
from models.combined import combine_1x2

MARKETS = {
    "1x2": lambda row: (
        "H" if row["home_goals"] > row["away_goals"]
        else ("D" if row["home_goals"] == row["away_goals"] else "A")
    ),
    "btts": lambda row: "yes" if (row["home_goals"] > 0 and row["away_goals"] > 0) else "no",
    "ou25": lambda row: "under" if (row["home_goals"] + row["away_goals"]) <= 2 else "over",
}


def _score_model(rows: list[dict], market: str) -> dict | None:
    if not any(market in row["markets"] for row in rows):
        return None
    actual_fn = MARKETS[market]
    return {
        "n": sum(1 for row in rows if market in row["markets"]),
        "log_loss": metrics.log_loss(rows, market, actual_fn),
        "brier": metrics.brier_score(rows, market, actual_fn),
        "calibration": metrics.calibration_table(rows, market, actual_fn),
        "fair_odds_roi": metrics.fair_odds_roi(rows, market, actual_fn),
    }


def _combined_1x2_rows(ensemble_rows: list[dict], logreg_rows: list[dict]) -> list[dict]:
    """ONE match-winner row per fixture where both baselines produced a prediction -- equal-
    weighted average of the ensemble's and the logistic regression's own (H, D, A), via
    `models.combined.combine_1x2`. Matched by (date, home, away) rather than list position,
    since each baseline can skip different fixtures (different min-training-rows gates)."""
    by_key = {(r["date"], r["home"], r["away"]): r for r in logreg_rows}
    combined = []
    for erow in ensemble_rows:
        key = (erow["date"], erow["home"], erow["away"])
        lrow = by_key.get(key)
        if lrow is None:
            continue
        e = erow["markets"]["1x2"]
        l = lrow["markets"]["1x2"]
        h, d, a = combine_1x2((e["H"], e["D"], e["A"]), (l["H"], l["D"], l["A"]))
        combined.append({
            "date": erow["date"], "home": erow["home"], "away": erow["away"],
            "home_goals": erow["home_goals"], "away_goals": erow["away_goals"],
            "markets": {"1x2": {"H": h, "D": d, "A": a}},
        })
    return combined


def run(db: Session, competition_code: str, warmup: int = 40) -> dict:
    matches = load_finished_matches(db, competition_code)

    ensemble_rows, fitted_alpha = football_poisson_elo.walk_forward(matches, warmup=warmup)
    logreg_rows = football_logreg.walk_forward(matches, warmup=warmup)
    combined_rows = _combined_1x2_rows(ensemble_rows, logreg_rows)

    report = {
        "competition_code": competition_code,
        "total_finished_matches": len(matches),
        "warmup": warmup,
        "fitted_calibration_alpha": fitted_alpha,
        "models": {
            "poisson_elo_form": {
                "scored_matches": len(ensemble_rows),
                "markets": {m: _score_model(ensemble_rows, m) for m in MARKETS},
            },
            "logistic_regression": {
                "scored_matches": len(logreg_rows),
                "markets": {m: _score_model(logreg_rows, m) for m in MARKETS},
            },
            "combined (this is the single match-winner % used outside this comparison)": {
                "scored_matches": len(combined_rows),
                "markets": {"1x2": _score_model(combined_rows, "1x2")},
            },
        },
    }
    return report


def render(report: dict) -> str:
    lines = [
        f"Walk-forward backtest -- {report['competition_code']}",
        f"  {report['total_finished_matches']} finished matches ingested, "
        f"warmup={report['warmup']}, calibration alpha refit on an earlier split "
        f"(held out from the scored matches below) = {report['fitted_calibration_alpha']:.2f}",
        "",
    ]
    for model_name, model_report in report["models"].items():
        lines.append(f"== {model_name} ({model_report['scored_matches']} scored matches) ==")
        for market, m in model_report["markets"].items():
            if m is None:
                lines.append(f"  {market}: not predicted by this model")
                continue
            lines.append(
                f"  {market}: n={m['n']}  log_loss={m['log_loss']:.3f}  brier={m['brier']:.3f}"
            )
            roi = m["fair_odds_roi"]
            if roi:
                lines.append(
                    f"    fair-odds sanity check: hit_rate={roi['hit_rate']*100:.1f}%  "
                    f"roi={roi['roi']*100:+.1f}%  (own fair price, not a real-money edge claim)"
                )
            for bucket in m["calibration"]:
                lines.append(
                    f"    predicted {bucket['predicted']*100:>5.1f}%  ->  actual "
                    f"{bucket['actual_rate']*100:>5.1f}%  (n={bucket['n']})"
                )
        lines.append("")
    lines.append(
        "NOTE: real market ROI/CLV (model vs. actual bookmaker prices, not the model's own fair "
        "odds) is not computed here -- odds_history has no pre-kickoff price for matches that "
        "already finished before Phase 1 started ingesting it. That becomes available "
        "prospectively as new picks are posted and settled (Phase 4), not retroactively."
    )
    lines.append(
        "NOTE: sample size is thin -- one competition, one partial season. Treat these numbers "
        "as provisional until more history/leagues are ingested, not as a go/no-go verdict."
    )
    return "\n".join(lines)
