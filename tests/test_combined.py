"""Correctness tests for models/combined.py's combine_1x2 -- the single match-winner blend used
outside Phase 2's own model-vs-model backtest comparison."""
import pytest

from models.combined import combine_1x2


def test_combine_1x2_averages_two_predictions_equally():
    h, d, a = combine_1x2((0.6, 0.2, 0.2), (0.4, 0.4, 0.2))
    assert h == pytest.approx(0.5)
    assert d == pytest.approx(0.3)
    assert a == pytest.approx(0.2)


def test_combine_1x2_renormalizes_three_predictions():
    h, d, a = combine_1x2((0.5, 0.3, 0.2), (0.7, 0.1, 0.2), (0.6, 0.2, 0.2))
    assert h + d + a == pytest.approx(1.0)
    assert h == pytest.approx(0.6)


def test_combine_1x2_with_a_single_prediction_returns_it_unchanged():
    h, d, a = combine_1x2((0.5, 0.3, 0.2))
    assert (h, d, a) == pytest.approx((0.5, 0.3, 0.2))


def test_combine_1x2_raises_on_no_predictions():
    with pytest.raises(ValueError):
        combine_1x2()
