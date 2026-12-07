"""Champion/challenger comparison: scores two sets of walk-forward-shaped rows (the same
{"date","home","away","home_goals","away_goals","markets"} shape every baseline's walk_forward()
output uses) on the most recent `window_matches` fixtures common to both, and decides whether the
challenger replaces the champion. Generalizes the apples-to-apples discipline
`backtest/walkforward.py`'s `_phase3_gate` already uses for the Phase 3 ship decision to any two
models being compared for promotion (scheduler/retrain.py).
"""
from __future__ import annotations

from backtest import metrics

MARKET_ACTUAL_FNS = {
    "1x2": lambda row: (
        "H" if row["home_goals"] > row["away_goals"]
        else ("D" if row["home_goals"] == row["away_goals"] else "A")
    ),
}


def _intersect_by_key(rows_a: list[dict], rows_b: list[dict]) -> tuple[list[dict], list[dict]]:
    by_a = {(r["date"], r["home"], r["away"]): r for r in rows_a}
    by_b = {(r["date"], r["home"], r["away"]): r for r in rows_b}
    shared = sorted(set(by_a) & set(by_b))
    return [by_a[k] for k in shared], [by_b[k] for k in shared]


def challenger_vs_champion(
    champion_rows: list[dict], challenger_rows: list[dict], window_matches: int, market: str = "1x2",
) -> dict:
    """Compares the two models on the most recent `window_matches` fixtures both have a
    prediction for -- the "held-out recent window" PLAN.md's Phase 4 calls for. `champion_rows`
    must come from scoring the champion's FROZEN parameters on fresh data (e.g.
    football_poisson_elo.evaluate_recent / football_logreg.predict_recent), never from re-running
    the champion's own fit -- two calls to the same deterministic function would always tie.

    A challenger needs to beat the champion on log loss to win; anything else (including a tie,
    or too little overlapping data) means the champion keeps its job -- promotion requires
    evidence, not the absence of evidence against it.
    """
    champ_shared, chall_shared = _intersect_by_key(champion_rows, challenger_rows)
    champ_recent = champ_shared[-window_matches:]
    chall_recent = chall_shared[-window_matches:]

    actual_fn = MARKET_ACTUAL_FNS[market]
    champion_loss = metrics.log_loss(champ_recent, market, actual_fn) if champ_recent else None
    challenger_loss = metrics.log_loss(chall_recent, market, actual_fn) if chall_recent else None

    if not champ_recent or champion_loss is None or challenger_loss is None:
        return {
            "n": len(champ_recent), "champion_log_loss": champion_loss,
            "challenger_log_loss": challenger_loss, "challenger_wins": False,
            "reason": "not enough overlapping recent matches to compare",
        }
    return {
        "n": len(champ_recent), "champion_log_loss": champion_loss,
        "challenger_log_loss": challenger_loss, "challenger_wins": challenger_loss < champion_loss,
        "reason": None,
    }
