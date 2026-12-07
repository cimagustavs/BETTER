"""Deep baseline (Phase 3): a small PyTorch MLP over a richer point-in-time feature vector than
football_logreg.py's three -- elo/form/rest plus each team's own attack/defense ratings and the
same expected-goals figures the Poisson ensemble uses, so the network gets strictly more of what's
already proven safe to compute before kickoff, not features that need new data.

What's NOT in the feature vector, and why: PLAN.md flagged lineup/injury flags (API-Football) as
"a natural Phase 3 addition" once a model could use a richer feature set. They still aren't wired
in here -- ingestion/api_football.py's lineups are a pre-match snapshot (each fetch deletes and
replaces the previous one; see its docstring), so there is no point-in-time historical record of
who was out for a match that has already finished. Backtesting a feature that was never actually
captured for past matches would mean fabricating it. Lineup/injury flags become usable once this
model runs prospectively on upcoming fixtures (Phase 4+), not retroactively here.

Same leakage discipline as football_logreg.py: every row's features come from team stats built
only from matches strictly before that row's own kickoff (`_build_feature_cache`), and the model
is retrained from scratch at each walk-forward step on only the rows before it.

Calibration: fit a single temperature T (a multiclass generalization of Platt scaling: divide the
logits by T before softmax) by grid search on an early chronological split, exactly like
football_poisson_elo.py's CALIBRATION_ALPHA -- never applied to, or graded on, the same matches it
was fit on.

Given how little data currently exists (on the order of a hundred scored matches -- see PLAN.md's
Phase 2 backtest), a 9-feature neural net retrained from scratch at every step is quite likely to
generalize worse than the much simpler baselines, not better. That would be the expected, honest
outcome of running this backtest now, not a sign something is broken -- see
backtest/walkforward.py's gate: this model only replaces the Phase 2 baseline if it actually beats
it out-of-sample, on the same matches.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import torch
from torch import nn

from features import football
from features.pointintime import MatchRecord, rest_days_before

MIN_TRAIN_ROWS = 30
NEUTRAL_REST_DAYS = 7.0
TRAIN_SEED = 42
EPOCHS = 150
LEARNING_RATE = 0.02
HIDDEN = (16, 8)

_LABELS = ("H", "D", "A")
_LABEL_IDX = {"H": 0, "D": 1, "A": 2}


def _outcome(m: MatchRecord) -> str:
    if m.home_goals > m.away_goals:
        return "H"
    if m.home_goals == m.away_goals:
        return "D"
    return "A"


def _features(stats: dict, prior: list[MatchRecord], m: MatchRecord, min_games: int) -> list[float] | None:
    teams = stats["teams"]
    if m.home not in teams or m.away not in teams:
        return None
    home, away = teams[m.home], teams[m.away]
    if home["games"] < min_games or away["games"] < min_games:
        return None

    elo = stats.get("elo", {})
    elo_diff = elo.get(m.home, football.ELO_START) - elo.get(m.away, football.ELO_START)
    form_diff = home["form_ppg"] - away["form_ppg"]

    home_rest = rest_days_before(prior, m.home, m.date) or NEUTRAL_REST_DAYS
    away_rest = rest_days_before(prior, m.away, m.date) or NEUTRAL_REST_DAYS
    rest_diff = home_rest - away_rest

    exp_home_goals = stats["league_avg_home_goals"] * home["home_attack"] * away["away_defense"]
    exp_away_goals = stats["league_avg_away_goals"] * away["away_attack"] * home["home_defense"]

    return [
        elo_diff, form_diff, rest_diff,
        home["home_attack"], home["home_defense"],
        away["away_attack"], away["away_defense"],
        exp_home_goals, exp_away_goals,
    ]


@dataclass(frozen=True)
class _CachedRow:
    features: list[float]
    outcome: str


def _build_feature_cache(matches: list[MatchRecord], min_games: int) -> dict[int, _CachedRow]:
    cache: dict[int, _CachedRow] = {}
    for j, m in enumerate(matches):
        stats_j = football.build_team_stats(matches[:j])
        if stats_j is None:
            continue
        feats = _features(stats_j, matches[:j], m, min_games)
        if feats is None:
            continue
        cache[j] = _CachedRow(features=feats, outcome=_outcome(m))
    return cache


class _MLP(nn.Module):
    def __init__(self, n_features: int):
        super().__init__()
        h1, h2 = HIDDEN
        self.net = nn.Sequential(
            nn.Linear(n_features, h1), nn.ReLU(),
            nn.Linear(h1, h2), nn.ReLU(),
            nn.Linear(h2, 3),
        )

    def forward(self, x):
        return self.net(x)


def _standardize_fit(X: list[list[float]]) -> tuple[list[float], list[float]]:
    """Mean/std computed from the TRAINING rows only -- the query row is transformed with these,
    never folded into them, so standardization can't leak anything about the match being scored."""
    n = len(X)
    n_feat = len(X[0])
    means = [sum(row[k] for row in X) / n for k in range(n_feat)]
    stds = []
    for k in range(n_feat):
        var = sum((row[k] - means[k]) ** 2 for row in X) / n
        stds.append(max(math.sqrt(var), 1e-6))
    return means, stds


def _standardize_apply(row: list[float], means: list[float], stds: list[float]) -> list[float]:
    return [(v - m) / s for v, m, s in zip(row, means, stds)]


def _train_and_predict_logits(
    X_train: list[list[float]], y_train: list[str], x_query: list[float],
) -> tuple[float, float, float]:
    """Trains a fresh small MLP from scratch on (X_train, y_train) and returns the raw logits
    (NOT softmax-ed -- calibration happens later, on a held-out split) for x_query. Seeded with a
    fixed constant, never anything data-dependent, so the SAME (X_train, x_query) always produces
    the SAME output -- required for the truncation-invariance leakage test, and for a walk-forward
    backtest to be reproducible at all."""
    means, stds = _standardize_fit(X_train)
    X = torch.tensor([_standardize_apply(row, means, stds) for row in X_train], dtype=torch.float32)
    y = torch.tensor([_LABEL_IDX[label] for label in y_train], dtype=torch.long)

    torch.manual_seed(TRAIN_SEED)
    model = _MLP(n_features=len(X_train[0]))
    optimizer = torch.optim.Adam(model.parameters(), lr=LEARNING_RATE)
    loss_fn = nn.CrossEntropyLoss()

    model.train()
    for _ in range(EPOCHS):
        optimizer.zero_grad()
        loss = loss_fn(model(X), y)
        loss.backward()
        optimizer.step()

    model.eval()
    with torch.no_grad():
        x = torch.tensor([_standardize_apply(x_query, means, stds)], dtype=torch.float32)
        logits = model(x)[0]
    return float(logits[0]), float(logits[1]), float(logits[2])


def fit_temperature(
    rows: list[tuple[tuple[float, float, float], str]],
    candidates: tuple[float, ...] = tuple(i / 10 for i in range(5, 31)),
) -> float:
    """Grid-search a single temperature T minimizing multiclass log loss on `rows` -- (logits,
    actual) pairs. Candidates run 0.5 (sharpen) to 3.0 (flatten); 1.0 is "no change". Callers fit
    this on one window and apply the chosen T to a different, later window -- fitting and grading
    on the same matches is exactly the overfitting PLAN.md calls out."""
    best_t, best_loss = 1.0, float("inf")
    for t in candidates:
        loss = 0.0
        for logits, actual in rows:
            probs = _softmax_with_temperature(logits, t)
            loss += -math.log(max(probs[actual], 1e-9))
        loss /= len(rows)
        if loss < best_loss:
            best_t, best_loss = t, loss
    return best_t


def _softmax_with_temperature(logits: tuple[float, float, float], t: float) -> dict[str, float]:
    scaled = [v / t for v in logits]
    m = max(scaled)
    exps = [math.exp(v - m) for v in scaled]
    total = sum(exps)
    return {label: e / total for label, e in zip(_LABELS, exps)}


def walk_forward(
    matches: list[MatchRecord], warmup: int = 40, min_games: int = 6, temp_fit_fraction: float = 0.5,
) -> tuple[list[dict], float]:
    """Same walk-forward discipline as the baselines: retrains from scratch at each step on only
    the rows strictly before it, then splits the scorable matches chronologically -- the first
    `temp_fit_fraction` fit the calibration temperature, the rest are reported, scored with that
    fitted temperature, never the other way around.

    Returns (rows, fitted_temperature). Each row: {date, home, away, home_goals, away_goals,
    markets: {"1x2": {H, D, A}}} -- same shape the other baselines use, minus the markets this
    model doesn't predict, so backtest/walkforward.py scores it the same way.
    """
    cache = _build_feature_cache(matches, min_games)
    logits_by_index: dict[int, tuple[tuple[float, float, float], str]] = {}

    for i in range(warmup, len(matches)):
        if i not in cache:
            continue
        train_idx = [j for j in cache if j < i]
        if len(train_idx) < MIN_TRAIN_ROWS:
            continue
        y_train = [cache[j].outcome for j in train_idx]
        if len(set(y_train)) < 2:
            continue

        X_train = [cache[j].features for j in train_idx]
        logits = _train_and_predict_logits(X_train, y_train, cache[i].features)
        logits_by_index[i] = (logits, cache[i].outcome)

    ordered = sorted(logits_by_index)
    split_at = ordered[int(len(ordered) * temp_fit_fraction)] if ordered else 0
    fit_rows = [logits_by_index[i] for i in ordered if i < split_at]
    fitted_t = fit_temperature(fit_rows) if len(fit_rows) >= 10 else 1.0

    rows = []
    for i in ordered:
        if i < split_at:
            continue
        logits, _actual = logits_by_index[i]
        probs = _softmax_with_temperature(logits, fitted_t)
        m = matches[i]
        rows.append({
            "date": m.date, "home": m.home, "away": m.away,
            "home_goals": m.home_goals, "away_goals": m.away_goals,
            "markets": {"1x2": probs},
        })
    return rows, fitted_t
