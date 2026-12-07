"""Logistic-regression baseline -- the second baseline PLAN.md calls for, independent of the
Poisson+Elo+form ensemble. Three features only (Elo diff, form diff, rest-days diff): this is
meant to be a simple, honest comparison point for the ensemble and the eventual deep model, not
a second attempt at the same ensemble.

Walk-forward correctness here is subtler than it looks: training on "elo/form as they stand
today" to predict an EARLIER match would leak the outcomes of everything between that match and
today into its own training features. So every row's features are computed once, from the team
stats as of that row's own kickoff (`matches[:j]`, never `matches[:i]` for a later `i`) -- see
`_build_feature_cache()`. That cache is built once per backtest; refitting the model at each
step `i` on `{rows where j < i}` then only ever reuses already-safe rows.
"""
from __future__ import annotations

import os
import pickle
from dataclasses import dataclass

from sklearn.linear_model import LogisticRegression

from features import football
from features.pointintime import MatchRecord, rest_days_before

MIN_TRAIN_ROWS = 20
NEUTRAL_REST_DAYS = 7.0


def _outcome(m: MatchRecord) -> str:
    if m.home_goals > m.away_goals:
        return "H"
    if m.home_goals == m.away_goals:
        return "D"
    return "A"


def _features_for(
    stats: dict, prior: list[MatchRecord], home: str, away: str, date, min_games: int,
) -> list[float] | None:
    teams = stats["teams"]
    if home not in teams or away not in teams:
        return None
    if teams[home]["games"] < min_games or teams[away]["games"] < min_games:
        return None

    elo = stats.get("elo", {})
    elo_diff = elo.get(home, football.ELO_START) - elo.get(away, football.ELO_START)
    form_diff = teams[home]["form_ppg"] - teams[away]["form_ppg"]

    home_rest = rest_days_before(prior, home, date) or NEUTRAL_REST_DAYS
    away_rest = rest_days_before(prior, away, date) or NEUTRAL_REST_DAYS
    rest_diff = home_rest - away_rest

    return [elo_diff, form_diff, rest_diff]


def _features(stats: dict, prior: list[MatchRecord], m: MatchRecord, min_games: int) -> list[float] | None:
    return _features_for(stats, prior, m.home, m.away, m.date, min_games)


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


def walk_forward(
    matches: list[MatchRecord], warmup: int = 40, min_games: int = 6,
) -> list[dict]:
    """Returns a list of {date, home, away, home_goals, away_goals, markets: {"1x2": {H,D,A}}}
    dicts -- the same shape the ensemble baseline's rows use (minus the markets it doesn't
    predict), so backtest/walkforward.py can score both the same way."""
    cache = _build_feature_cache(matches, min_games)
    rows = []

    for i in range(warmup, len(matches)):
        if i not in cache:
            continue
        train_idx = [j for j in cache if j < i]
        if len(train_idx) < MIN_TRAIN_ROWS:
            continue
        y_train = [cache[j].outcome for j in train_idx]
        if len(set(y_train)) < 2:
            continue  # sklearn needs at least 2 distinct classes to fit

        X_train = [cache[j].features for j in train_idx]
        model = LogisticRegression(max_iter=1000).fit(X_train, y_train)

        proba = model.predict_proba([cache[i].features])[0]
        probs = {"H": 0.0, "D": 0.0, "A": 0.0}
        probs.update(dict(zip(model.classes_, proba)))

        m = matches[i]
        rows.append({
            "date": m.date, "home": m.home, "away": m.away,
            "home_goals": m.home_goals, "away_goals": m.away_goals,
            "markets": {"1x2": probs},
        })
    return rows


@dataclass(frozen=True)
class FittedLogreg:
    """A frozen, already-trained model -- predicting with it never refits, unlike `walk_forward`'s
    per-step retrain. This is what the champion/challenger promotion gate compares: the champion's
    frozen fit from its last promotion (loaded from `artifact_path`) against a fresh `fit()` on
    all currently-ingested data (the challenger), both scored with `predict_recent()`."""

    sklearn_model: LogisticRegression
    trained_through_index: int  # len(matches) it was fit on -- bookkeeping/debugging only


def fit(matches: list[MatchRecord], min_games: int = 6) -> FittedLogreg | None:
    """Fits one LogisticRegression on every leakage-safe row available in `matches` (each row's
    own features still computed from `matches[:j]`, never from the full set) -- "retrain on
    everything ingested so far," the production counterpart to `walk_forward`'s per-step
    historical refit. Returns None if there isn't enough leakage-safe data to fit yet."""
    cache = _build_feature_cache(matches, min_games)
    if len(cache) < MIN_TRAIN_ROWS:
        return None
    ordered = sorted(cache)
    X = [cache[j].features for j in ordered]
    y = [cache[j].outcome for j in ordered]
    if len(set(y)) < 2:
        return None  # sklearn needs at least 2 distinct classes to fit
    model = LogisticRegression(max_iter=1000).fit(X, y)
    return FittedLogreg(sklearn_model=model, trained_through_index=len(matches))


def predict_recent(
    matches: list[MatchRecord], fitted: FittedLogreg, window_matches: int, min_games: int = 6,
) -> list[dict]:
    """Scores the most recent `window_matches` fixtures using an ALREADY-FITTED model -- no
    refitting at each step. How a champion's frozen coefficients get evaluated on fresh matches
    for the promotion gate (backtest/promotion.py)."""
    cache = _build_feature_cache(matches, min_games)
    rows = []
    for i in sorted(cache):
        proba = fitted.sklearn_model.predict_proba([cache[i].features])[0]
        probs = {"H": 0.0, "D": 0.0, "A": 0.0}
        probs.update(dict(zip(fitted.sklearn_model.classes_, proba)))
        m = matches[i]
        rows.append({
            "date": m.date, "home": m.home, "away": m.away,
            "home_goals": m.home_goals, "away_goals": m.away_goals,
            "markets": {"1x2": probs},
        })
    return rows[-window_matches:]


def predict_match(
    matches: list[MatchRecord], fitted: FittedLogreg, home: str, away: str,
    as_of, min_games: int = 6,
) -> dict[str, float] | None:
    """1X2 probabilities for a fixture that hasn't been played yet -- `home`/`away` need not
    appear anywhere in `matches`' own rows as a pairing, only as teams with enough prior games.
    `matches` should already be point-in-time correct for `as_of` (i.e. everything in it kicked
    off before `as_of` -- see `features.pointintime.load_finished_matches`), since this trusts it
    as "everything known so far" when computing Elo/form/rest. Returns None if either team doesn't
    have `min_games` games yet -- the same "not enough history" case `walk_forward` silently skips,
    surfaced here instead of silently predicted, since there's no later row to skip to."""
    stats = football.build_team_stats(matches)
    if stats is None:
        return None
    feats = _features_for(stats, matches, home, away, as_of, min_games)
    if feats is None:
        return None
    proba = fitted.sklearn_model.predict_proba([feats])[0]
    probs = {"H": 0.0, "D": 0.0, "A": 0.0}
    probs.update(dict(zip(fitted.sklearn_model.classes_, proba)))
    return probs


def save(fitted: FittedLogreg, path: str) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "wb") as f:
        pickle.dump(fitted, f)


def load(path: str) -> FittedLogreg | None:
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        return pickle.load(f)
