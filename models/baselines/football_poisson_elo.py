"""Poisson+Dixon-Coles+Elo+form ensemble baseline -- ported from the old soccer_model.py's
match_probabilities(), unchanged in its math, split from feature-building (features/football.py)
per PLAN.md's module layout.

One thing is deliberately NOT carried over as a hand-set constant: CALIBRATION_ALPHA. The old
code shrank the consensus toward the league base rate by a fixed 0.3, "tuned on 4 leagues' 2025
seasons by eyeballing backtest.py's own output" -- exactly the overfitting trap the brief warns
against. `DEFAULT_CALIBRATION_ALPHA` below is that same prior value, used only as a starting
point / fallback; `backtest/walkforward.py` refits alpha via `fit_calibration_alpha()` on a
held-out split instead of grading it on the same data it's tuned on.

DC_RHO and the ELO_* constants are standard literature priors (Dixon-Coles' own low-score
correction, conventional Elo home-advantage/K-factor ranges), not something this phase re-derives
-- flagged here rather than silently treated as validated, since re-deriving them properly (a
real MLE fit, not another eyeballed constant) is future work, not done in this pass.
"""
from __future__ import annotations

import math

from features import football as football_features
from features.football import elo_result, form_result
from features.pointintime import MatchRecord

MAX_GOALS = 8
DC_RHO = -0.10  # Dixon-Coles low-score correction: lifts 0-0/1-1, trims 1-0/0-1 vs. plain Poisson
DEFAULT_CALIBRATION_ALPHA = 0.3
# Asian handicap lines this model reports a probability for (added 2026-12-08, per your "go
# further with all the bets it analyses" request). Half-goal lines only, deliberately: they can
# never push (hg - ag is always an integer, never exactly equal to a half-line), so "home covers"
# and "away covers" are complementary and sum to 1 -- no split-stake/push logic needed, the same
# simplicity over/under's half-goal lines already rely on. Whole-number lines (pick'em, -1, -2...)
# and quarter lines (-0.25, -0.75...) are deliberately NOT covered: both can push or split a stake
# across two lines, which is real additional settlement complexity this pass doesn't take on.
HANDICAP_LINES = (0.5, 1.5, 2.5)


def poisson_pmf(k: int, lam: float) -> float:
    return (lam**k) * math.exp(-lam) / math.factorial(k)


def _dc_tau(x: int, y: int, lam: float, mu: float, rho: float = DC_RHO) -> float:
    if x == 0 and y == 0:
        return 1.0 - lam * mu * rho
    if x == 0 and y == 1:
        return 1.0 + lam * rho
    if x == 1 and y == 0:
        return 1.0 + mu * rho
    if x == 1 and y == 1:
        return 1.0 - rho
    return 1.0


def _raw_consensus(stats: dict, home_team: str, away_team: str, min_games: int) -> dict | None:
    """The ensemble's 1X2 + goal-grid output BEFORE the calibration shrink -- split out so
    `fit_calibration_alpha` can grid-search the shrink against real match outcomes without
    hand-applying (and therefore hand-grading) any particular alpha first."""
    teams = stats["teams"]
    if home_team not in teams or away_team not in teams:
        return None
    home, away = teams[home_team], teams[away_team]

    if home["games"] < min_games or away["games"] < min_games:
        return None  # too little sample to trust this team's own rates yet

    exp_home_goals = stats["league_avg_home_goals"] * home["home_attack"] * away["away_defense"]
    exp_away_goals = stats["league_avg_away_goals"] * away["away_attack"] * home["home_defense"]

    grid = {}
    for hg in range(MAX_GOALS + 1):
        for ag in range(MAX_GOALS + 1):
            p = poisson_pmf(hg, exp_home_goals) * poisson_pmf(ag, exp_away_goals)
            p *= _dc_tau(hg, ag, exp_home_goals, exp_away_goals)
            grid[(hg, ag)] = max(p, 0.0)
    gsum = sum(grid.values())
    if gsum == 0:
        return None
    grid = {k: v / gsum for k, v in grid.items()}

    pdc_home = sum(p for (hg, ag), p in grid.items() if hg > ag)
    pdc_draw = sum(p for (hg, ag), p in grid.items() if hg == ag)
    pdc_away = sum(p for (hg, ag), p in grid.items() if hg < ag)

    elo_home, elo_draw, elo_away = elo_result(stats, home_team, away_team)
    form_home, form_draw, form_away = form_result(stats, home_team, away_team)

    home_win = (pdc_home + elo_home + form_home) / 3.0
    draw = (pdc_draw + elo_draw + form_draw) / 3.0
    away_win = (pdc_away + elo_away + form_away) / 3.0
    total = home_win + draw + away_win

    return {
        "home_win": home_win / total,
        "draw": draw / total,
        "away_win": away_win / total,
        "exp_home_goals": exp_home_goals,
        "exp_away_goals": exp_away_goals,
        "grid": grid,
        "base_rate": stats.get("base_rate") or (1 / 3, 1 / 3, 1 / 3),
        "models": {
            "poisson_dc": (pdc_home, pdc_draw, pdc_away),
            "elo": (elo_home, elo_draw, elo_away),
            "form": (form_home, form_draw, form_away),
        },
    }


def _shrink_to_base_rate(raw: dict, alpha: float) -> tuple[float, float, float]:
    base = raw["base_rate"]
    home_win = (1 - alpha) * raw["home_win"] + alpha * base[0]
    draw = (1 - alpha) * raw["draw"] + alpha * base[1]
    away_win = (1 - alpha) * raw["away_win"] + alpha * base[2]
    total = home_win + draw + away_win
    return home_win / total, draw / total, away_win / total


def _handicap_probs(grid: dict, lines: tuple[float, ...] = HANDICAP_LINES) -> dict[float, dict[str, float]]:
    """{line: {"home": p, "away": p}} for each half-goal line in `lines` -- "home" is the
    probability the HOME team covers a handicap of -line (wins by more than `line`), "away" the
    probability the AWAY team covers +line (loses by less than `line`, draws, or wins outright).
    Always complementary (sum to 1): see HANDICAP_LINES' own comment for why half-goal lines never
    push."""
    probs = {}
    for line in lines:
        home = sum(p for (hg, ag), p in grid.items() if (hg - ag) > line)
        probs[line] = {"home": home, "away": 1 - home}
    return probs


def match_probabilities(
    stats: dict, home_team: str, away_team: str,
    min_games: int = 6, calibration_alpha: float = DEFAULT_CALIBRATION_ALPHA,
) -> dict | None:
    """Multi-market probabilities for one match: 1X2, over/under (1.5/2.5/3.5), both-teams-to-
    score, Asian handicap (0.5/1.5/2.5, half-goal lines only -- see HANDICAP_LINES), and the most
    likely scorelines. Every market comes from the same underlying model -- this is what
    PLAN.md's "real predictions in %, for different bets" requirement means in code: nothing here
    collapses the output down to a single headline pick."""
    raw = _raw_consensus(stats, home_team, away_team, min_games)
    if raw is None:
        return None

    home_win, draw, away_win = _shrink_to_base_rate(raw, calibration_alpha)
    grid = raw["grid"]

    top_scorelines = sorted(grid.items(), key=lambda x: -x[1])[:3]
    over_under = {}
    for line in (1.5, 2.5, 3.5):
        thresh = int(line)
        p_under = sum(p for (hg, ag), p in grid.items() if hg + ag <= thresh)
        over_under[line] = {"over": 1 - p_under, "under": p_under}
    btts_yes = sum(p for (hg, ag), p in grid.items() if hg > 0 and ag > 0)
    handicap = _handicap_probs(grid)

    return {
        "home_win": home_win,
        "draw": draw,
        "away_win": away_win,
        "exp_home_goals": raw["exp_home_goals"],
        "exp_away_goals": raw["exp_away_goals"],
        "top_scorelines": top_scorelines,
        "over_under": over_under,
        "btts_yes": btts_yes,
        "handicap": handicap,
        "models": raw["models"],
    }


def fit_calibration_alpha(
    rows: list[tuple[dict, str]], candidates: tuple[float, ...] = tuple(i / 20 for i in range(11)),
) -> float:
    """Grid-search alpha against multiclass log loss on `rows` -- (raw_consensus, actual) pairs
    from `_raw_consensus()`, where actual is "H"/"D"/"A". Callers fit this on one window and
    apply the chosen alpha to a *different*, later window -- fitting and grading on the same
    matches is exactly the overfitting PLAN.md calls out."""
    best_alpha, best_loss = DEFAULT_CALIBRATION_ALPHA, float("inf")
    for a in candidates:
        loss = 0.0
        for raw, actual in rows:
            home_win, draw, away_win = _shrink_to_base_rate(raw, a)
            p = {"H": home_win, "D": draw, "A": away_win}
            loss += -math.log(max(p[actual], 1e-9))
        loss /= len(rows)
        if loss < best_loss:
            best_alpha, best_loss = a, loss
    return best_alpha


def walk_forward(
    matches: list[MatchRecord], warmup: int = 40, min_games: int = 6,
    alpha_fit_fraction: float = 0.5, pooled: bool = False,
) -> tuple[list[dict], float]:
    """Rebuilds `features.football.build_team_stats` from only the matches before each step
    (matching the original backtest.py's "no lookahead" design exactly), then splits the
    scorable matches chronologically: the first `alpha_fit_fraction` are used only to refit
    CALIBRATION_ALPHA (via `fit_calibration_alpha`), and metrics are reported only on the later
    held-out matches, scored with that fitted alpha -- never the other way around.

    Returns (rows, fitted_alpha). Each row: {date, home, away, home_goals, away_goals, markets:
    {"1x2": {H,D,A}, "btts": {yes,no}, "ou25": {over,under}}}.
    """
    raw_by_index: dict[int, tuple[dict, str]] = {}
    for i in range(warmup, len(matches)):
        stats = football_features.build_team_stats(matches[:i], pooled=pooled)
        if stats is None:
            continue
        m = matches[i]
        raw = _raw_consensus(stats, m.home, m.away, min_games)
        if raw is None:
            continue
        actual = "H" if m.home_goals > m.away_goals else ("D" if m.home_goals == m.away_goals else "A")
        raw_by_index[i] = (raw, actual)

    ordered = sorted(raw_by_index)
    split_at = ordered[int(len(ordered) * alpha_fit_fraction)] if ordered else 0
    fit_rows = [raw_by_index[i] for i in ordered if i < split_at]
    fitted_alpha = fit_calibration_alpha(fit_rows) if len(fit_rows) >= 10 else DEFAULT_CALIBRATION_ALPHA

    rows = []
    for i in ordered:
        if i < split_at:
            continue  # reserved for fitting alpha, not for grading it
        raw, _actual = raw_by_index[i]
        m = matches[i]
        home_win, draw, away_win = _shrink_to_base_rate(raw, fitted_alpha)
        grid = raw["grid"]
        p_under25 = sum(p for (hg, ag), p in grid.items() if hg + ag <= 2)
        btts_yes = sum(p for (hg, ag), p in grid.items() if hg > 0 and ag > 0)

        rows.append({
            "date": m.date, "home": m.home, "away": m.away,
            "home_goals": m.home_goals, "away_goals": m.away_goals,
            "markets": {
                "1x2": {"H": home_win, "D": draw, "A": away_win},
                "btts": {"yes": btts_yes, "no": 1 - btts_yes},
                "ou25": {"over": 1 - p_under25, "under": p_under25},
            },
        })
    return rows, fitted_alpha


def evaluate_recent(
    matches: list[MatchRecord], alpha: float, window_matches: int, warmup: int = 40,
    min_games: int = 6, pooled: bool = False,
) -> list[dict]:
    """Scores the most recent `window_matches` fixtures using a FIXED `alpha` -- no internal
    grid-search/refit. This is how a champion's already-chosen calibration gets evaluated on
    fresh data for the promotion gate (backtest/promotion.py): `walk_forward()` always refits its
    own alpha from scratch, so calling it twice on the same match history is not a real
    "champion vs challenger" comparison -- it's the same deterministic function called twice.
    """
    rows = []
    for i in range(warmup, len(matches)):
        stats = football_features.build_team_stats(matches[:i], pooled=pooled)
        if stats is None:
            continue
        m = matches[i]
        raw = _raw_consensus(stats, m.home, m.away, min_games)
        if raw is None:
            continue
        home_win, draw, away_win = _shrink_to_base_rate(raw, alpha)
        grid = raw["grid"]
        p_under25 = sum(p for (hg, ag), p in grid.items() if hg + ag <= 2)
        btts_yes = sum(p for (hg, ag), p in grid.items() if hg > 0 and ag > 0)
        rows.append({
            "date": m.date, "home": m.home, "away": m.away,
            "home_goals": m.home_goals, "away_goals": m.away_goals,
            "markets": {
                "1x2": {"H": home_win, "D": draw, "A": away_win},
                "btts": {"yes": btts_yes, "no": 1 - btts_yes},
                "ou25": {"over": 1 - p_under25, "under": p_under25},
            },
        })
    return rows[-window_matches:]
