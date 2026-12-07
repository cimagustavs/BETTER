"""Correctness tests for the frozen-parameter evaluation support Phase 4's promotion gate needs:
football_poisson_elo.evaluate_recent (fixed alpha, no internal refit) and football_logreg's
fit/predict_recent/save/load (a frozen sklearn model, not a per-step refit).
"""
from datetime import datetime, timedelta, timezone

from features.pointintime import MatchRecord
from models.baselines import football_logreg, football_poisson_elo

TEAMS = ["Alpha", "Bravo", "Charlie", "Delta"]


def _gen_matches(n: int, start=datetime(2024, 1, 1, tzinfo=timezone.utc), score_seed: int = 0) -> list[MatchRecord]:
    matches = []
    date = start
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1 + score_seed % 2) % 4]
        if home == away:
            away = TEAMS[(i + 2) % 4]
        hg = (i * 7 + score_seed) % 4
        ag = (i * 3 + score_seed + 1) % 4
        matches.append(MatchRecord(date=date, home=home, away=away, home_goals=hg, away_goals=ag))
        date += timedelta(days=3)
    return matches


def test_evaluate_recent_returns_at_most_window_matches_rows():
    matches = _gen_matches(80)
    rows = football_poisson_elo.evaluate_recent(matches, alpha=0.3, window_matches=10, warmup=40)
    assert 0 < len(rows) <= 10


def test_evaluate_recent_never_refits_alpha_itself():
    # same matches, two different FIXED alphas -- if evaluate_recent refit alpha internally
    # (like walk_forward does), both calls would converge to the same chosen alpha and the
    # outputs could end up identical; since it must use exactly what's passed, 0.0 (no shrink
    # at all) and 0.9 (shrink hard toward the league base rate) must give different probabilities.
    matches = _gen_matches(80)
    rows_a = football_poisson_elo.evaluate_recent(matches, alpha=0.0, window_matches=10, warmup=40)
    rows_b = football_poisson_elo.evaluate_recent(matches, alpha=0.9, window_matches=10, warmup=40)

    by_date_a = {r["date"]: r["markets"]["1x2"] for r in rows_a}
    by_date_b = {r["date"]: r["markets"]["1x2"] for r in rows_b}
    shared = set(by_date_a) & set(by_date_b)
    assert shared
    assert any(by_date_a[d] != by_date_b[d] for d in shared)


def test_evaluate_recent_matches_walk_forwards_own_fitted_alpha_on_the_same_data():
    # sanity check: if we hand evaluate_recent the EXACT alpha walk_forward itself fit, the two
    # should agree on the matches they both score (same underlying math, just no internal refit).
    matches = _gen_matches(80)
    wf_rows, fitted_alpha = football_poisson_elo.walk_forward(matches, warmup=40)
    eval_rows = football_poisson_elo.evaluate_recent(matches, fitted_alpha, window_matches=1000, warmup=40)

    by_date_wf = {r["date"]: r["markets"]["1x2"] for r in wf_rows}
    by_date_eval = {r["date"]: r["markets"]["1x2"] for r in eval_rows}
    shared = set(by_date_wf) & set(by_date_eval)
    assert shared
    for d in shared:
        assert by_date_wf[d] == by_date_eval[d]


def test_logreg_fit_returns_none_with_too_little_data():
    matches = _gen_matches(5)
    assert football_logreg.fit(matches) is None


def test_logreg_fit_returns_a_fitted_model_with_enough_data():
    matches = _gen_matches(60)
    fitted = football_logreg.fit(matches)
    assert fitted is not None
    assert fitted.trained_through_index == 60


def test_predict_recent_uses_the_frozen_model_not_a_refit():
    matches = _gen_matches(60)
    fitted = football_logreg.fit(matches)
    rows = football_logreg.predict_recent(matches, fitted, window_matches=5)
    assert 0 < len(rows) <= 5
    for row in rows:
        probs = row["markets"]["1x2"]
        assert abs(sum(probs.values()) - 1.0) < 1e-6


def test_save_and_load_round_trips_the_same_predictions(tmp_path):
    matches = _gen_matches(60)
    fitted = football_logreg.fit(matches)
    path = str(tmp_path / "logreg.pkl")

    football_logreg.save(fitted, path)
    loaded = football_logreg.load(path)

    assert loaded is not None
    rows_original = football_logreg.predict_recent(matches, fitted, window_matches=5)
    rows_loaded = football_logreg.predict_recent(matches, loaded, window_matches=5)
    assert rows_original == rows_loaded


def test_load_returns_none_for_a_missing_file(tmp_path):
    assert football_logreg.load(str(tmp_path / "nope.pkl")) is None


def test_predict_match_returns_none_without_enough_games():
    matches = _gen_matches(5)  # too thin to clear min_games for any team
    fitted = football_logreg.fit(_gen_matches(60))
    as_of = matches[-1].date + timedelta(days=3)
    assert football_logreg.predict_match(matches, fitted, "Alpha", "Bravo", as_of) is None


def test_predict_match_returns_a_normalized_1x2_for_an_unplayed_fixture():
    matches = _gen_matches(60)
    fitted = football_logreg.fit(matches)
    as_of = matches[-1].date + timedelta(days=3)

    probs = football_logreg.predict_match(matches, fitted, "Alpha", "Bravo", as_of)

    assert probs is not None
    assert set(probs) == {"H", "D", "A"}
    assert abs(sum(probs.values()) - 1.0) < 1e-6


def test_predict_match_does_not_require_the_pairing_to_have_met_before():
    # Alpha and Charlie may never have played each other directly in the generated fixture list --
    # predict_match only needs each team's OWN history, not a prior head-to-head.
    matches = _gen_matches(60)
    fitted = football_logreg.fit(matches)
    as_of = matches[-1].date + timedelta(days=3)

    probs = football_logreg.predict_match(matches, fitted, "Alpha", "Charlie", as_of)

    assert probs is not None
