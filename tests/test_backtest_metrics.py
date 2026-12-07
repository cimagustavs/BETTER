"""Correctness tests for backtest/metrics.py's scoring functions, on hand-built synthetic rows
-- no DB, no models. Each test checks the function against a value worked out by hand, not
against another implementation of the same formula.
"""
from backtest import metrics


def _row(probs: dict, actual: str) -> dict:
    return {"markets": {"m": probs}, "actual": actual}


def _actual(row: dict) -> str:
    return row["actual"]


def test_log_loss_near_zero_for_confident_correct_predictions():
    rows = [_row({"A": 0.999999, "B": 0.000001}, "A") for _ in range(5)]
    loss = metrics.log_loss(rows, "m", _actual)
    assert loss < 1e-4


def test_log_loss_matches_hand_computed_value_for_fifty_fifty_calls():
    # Two rows, each called 50/50, one hits "A" and one hits "B" -- every row pays -log(0.5).
    rows = [_row({"A": 0.5, "B": 0.5}, "A"), _row({"A": 0.5, "B": 0.5}, "B")]
    loss = metrics.log_loss(rows, "m", _actual)
    assert loss is not None
    import math
    assert abs(loss - (-math.log(0.5))) < 1e-9


def test_log_loss_ignores_rows_that_do_not_predict_the_market():
    rows = [_row({"A": 0.9, "B": 0.1}, "A"), {"markets": {}, "actual": "A"}]
    loss = metrics.log_loss(rows, "m", _actual)
    import math
    assert abs(loss - (-math.log(0.9))) < 1e-9


def test_log_loss_is_none_when_no_row_predicts_the_market():
    assert metrics.log_loss([{"markets": {}, "actual": "A"}], "m", _actual) is None


def test_brier_score_is_zero_for_perfect_one_hot_predictions():
    rows = [_row({"A": 1.0, "B": 0.0}, "A"), _row({"A": 0.0, "B": 1.0}, "B")]
    assert metrics.brier_score(rows, "m", _actual) == 0.0


def test_brier_score_for_uniform_three_way_guess_matches_hand_computed_value():
    # 1/3-1/3-1/3 against a single correct outcome: (1/3-1)^2 + (1/3)^2 + (1/3)^2 = 6/9.
    row = _row({"H": 1 / 3, "D": 1 / 3, "A": 1 / 3}, "H")
    score = metrics.brier_score([row], "m", _actual)
    assert abs(score - 2 / 3) < 1e-9


def test_calibration_table_buckets_predicted_probability_and_tracks_hit_rate():
    # 10 rows all called at p=0.6 on their top pick; 6 hit, 4 miss -> actual_rate should be 0.6.
    rows = [_row({"yes": 0.6, "no": 0.4}, "yes" if i < 6 else "no") for i in range(10)]
    table = metrics.calibration_table(rows, "m", _actual)
    assert len(table) == 1
    assert abs(table[0]["predicted"] - 0.6) < 1e-9
    assert table[0]["actual_rate"] == 0.6
    assert table[0]["n"] == 10


def test_calibration_table_splits_into_separate_buckets_by_rounded_probability():
    # pick_fn (default: argmax) buckets by the TOP pick's own probability, not an arbitrary label.
    rows = [
        _row({"yes": 0.9, "no": 0.1}, "yes"),  # top pick "yes" @ 0.9 -> bucket 0.9, hit
        _row({"yes": 0.2, "no": 0.8}, "no"),   # top pick "no" @ 0.8 -> bucket 0.8, hit
    ]
    table = metrics.calibration_table(rows, "m", _actual)
    buckets = {b["predicted"]: b for b in table}
    assert buckets[0.9] == {"predicted": 0.9, "actual_rate": 1.0, "n": 1}
    assert buckets[0.8] == {"predicted": 0.8, "actual_rate": 1.0, "n": 1}


def test_fair_odds_roi_is_zero_when_hit_rate_exactly_matches_the_fair_price():
    # p=0.5 on every row's top pick, exactly half hit: fair-odds payout on a hit is (1/p - 1) =
    # 1 unit, loss on a miss is -1 unit -- equal counts net to zero, by construction.
    rows = [_row({"yes": 0.5, "no": 0.5}, "yes" if i % 2 == 0 else "no") for i in range(10)]
    roi = metrics.fair_odds_roi(rows, "m", _actual)
    assert roi["n"] == 10
    assert roi["hit_rate"] == 0.5
    assert abs(roi["roi"]) < 1e-9


def test_fair_odds_roi_is_positive_when_picks_hit_more_than_the_model_expected():
    # Called at p=0.5 but every single one hits -- the model was underconfident, so this should
    # show a positive ROI (wins more than its own fair price implies).
    rows = [_row({"yes": 0.5, "no": 0.5}, "yes") for _ in range(5)]
    roi = metrics.fair_odds_roi(rows, "m", _actual)
    assert roi["hit_rate"] == 1.0
    assert roi["roi"] > 0


def test_fair_odds_roi_is_none_when_no_row_predicts_the_market():
    assert metrics.fair_odds_roi([{"markets": {}, "actual": "A"}], "m", _actual) is None
