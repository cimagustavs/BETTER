"""Correctness tests for backtest/promotion.py's champion/challenger gate."""
from datetime import datetime, timedelta

from backtest.promotion import challenger_vs_champion

BASE = datetime(2026, 1, 1)


def _row(i, home_goals, away_goals, home_prob, draw_prob, away_prob):
    return {
        "date": BASE + timedelta(days=i), "home": "A", "away": "B",
        "home_goals": home_goals, "away_goals": away_goals,
        "markets": {"1x2": {"H": home_prob, "D": draw_prob, "A": away_prob}},
    }


def test_challenger_wins_when_its_log_loss_is_lower():
    # both predict the same 5 home wins; champion is close to right (confident+correct), the
    # challenger is confidently WRONG every time -- the champion should keep its job.
    champion_rows = [_row(i, 1, 0, 0.7, 0.2, 0.1) for i in range(5)]
    challenger_rows = [_row(i, 1, 0, 0.1, 0.2, 0.7) for i in range(5)]

    gate = challenger_vs_champion(champion_rows, challenger_rows, window_matches=5)

    assert gate["challenger_wins"] is False
    assert gate["champion_log_loss"] < gate["challenger_log_loss"]


def test_challenger_wins_when_it_is_the_more_confident_correct_model():
    champion_rows = [_row(i, 1, 0, 0.5, 0.3, 0.2) for i in range(5)]
    challenger_rows = [_row(i, 1, 0, 0.8, 0.1, 0.1) for i in range(5)]

    gate = challenger_vs_champion(champion_rows, challenger_rows, window_matches=5)

    assert gate["challenger_wins"] is True
    assert gate["challenger_log_loss"] < gate["champion_log_loss"]


def test_only_the_most_recent_window_is_scored():
    # the challenger is wrong on everything OLDER than the window, right within it -- only the
    # window should count, so the challenger should still win.
    old_wrong = [_row(i, 1, 0, 0.9, 0.05, 0.05) for i in range(10)]  # predicts A wins, but...
    for row in old_wrong:
        row["home_goals"], row["away_goals"] = 0, 1  # ...actually B wins every old match
    recent_right = [_row(i, 1, 0, 0.9, 0.05, 0.05) for i in range(10, 15)]
    champion_recent_right_but_less_confident = [_row(i, 1, 0, 0.5, 0.3, 0.2) for i in range(10, 15)]

    challenger_rows = old_wrong + recent_right
    champion_rows = old_wrong + champion_recent_right_but_less_confident

    gate = challenger_vs_champion(champion_rows, challenger_rows, window_matches=5)

    assert gate["n"] == 5
    assert gate["challenger_wins"] is True


def test_no_overlap_means_challenger_does_not_win():
    champion_rows = [_row(i, 1, 0, 0.6, 0.2, 0.2) for i in range(5)]
    challenger_rows = [
        {**_row(i, 1, 0, 0.9, 0.05, 0.05), "home": "C"} for i in range(5)
    ]

    gate = challenger_vs_champion(champion_rows, challenger_rows, window_matches=5)

    assert gate["challenger_wins"] is False
    assert gate["reason"] is not None


def test_empty_rows_do_not_crash():
    gate = challenger_vs_champion([], [], window_matches=5)
    assert gate["challenger_wins"] is False
    assert gate["n"] == 0
