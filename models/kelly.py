"""Phase 5's "Fractional Kelly / capped stake" box. Full Kelly is provably optimal only under
assumptions that don't hold here -- a correctly-known true probability, no estimation error, an
infinite bankroll -- so staking full Kelly on a model this young would size bets as if the model's
probability were exact. A fraction of Kelly plus a hard cap is standard practice specifically to
survive the model being somewhat wrong, not just a conservative preference.
"""
from __future__ import annotations

DEFAULT_KELLY_FRACTION = 0.25  # quarter-Kelly: a common, well-tested conservative fraction
DEFAULT_KELLY_CAP = 0.05       # never stake more than 5% of bankroll on one pick, however big the edge looks


def kelly_fraction(model_prob: float, book_price: float) -> float:
    """Full-Kelly fraction of bankroll for a single bet at these decimal odds. 0 when there's no
    edge (model_prob doesn't clear the book's implied probability) or the price gives no net odds
    (book_price <= 1)."""
    b = book_price - 1.0
    if b <= 0:
        return 0.0
    f = (model_prob * book_price - 1.0) / b
    return max(f, 0.0)


def stake_fraction(
    model_prob: float, book_price: float,
    fraction: float = DEFAULT_KELLY_FRACTION, cap: float = DEFAULT_KELLY_CAP,
) -> float:
    """`fraction` of full Kelly, then capped -- what `Pick.kelly_stake` stores: the fraction of
    bankroll to stake, not a currency amount."""
    return min(kelly_fraction(model_prob, book_price) * fraction, cap)
