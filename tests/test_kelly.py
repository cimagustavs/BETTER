from models.kelly import DEFAULT_KELLY_CAP, DEFAULT_KELLY_FRACTION, kelly_fraction, stake_fraction


def test_kelly_fraction_is_zero_with_no_edge():
    # model agrees exactly with the market's implied probability (1/2.0 = 0.5) -- no edge
    assert kelly_fraction(0.5, 2.0) == 0.0


def test_kelly_fraction_is_zero_when_model_is_worse_than_the_market():
    assert kelly_fraction(0.3, 2.0) == 0.0


def test_kelly_fraction_is_positive_with_a_real_edge():
    # model says 60% at a price implying 50% -- real edge
    f = kelly_fraction(0.6, 2.0)
    assert f > 0
    # full Kelly formula: (p*b - q)/b where b = book_price - 1
    assert f == (0.6 * 2.0 - 1.0) / 1.0


def test_kelly_fraction_handles_book_price_of_one():
    assert kelly_fraction(0.9, 1.0) == 0.0


def test_stake_fraction_applies_the_fraction_of_kelly():
    full = kelly_fraction(0.6, 2.0)
    staked = stake_fraction(0.6, 2.0, fraction=0.25, cap=1.0)
    assert staked == full * 0.25


def test_stake_fraction_is_capped():
    # a huge edge would otherwise demand a huge stake -- the cap always wins
    staked = stake_fraction(0.95, 10.0, fraction=1.0, cap=0.05)
    assert staked == 0.05


def test_stake_fraction_defaults_are_conservative():
    staked = stake_fraction(0.95, 10.0)
    assert staked <= DEFAULT_KELLY_CAP
    assert DEFAULT_KELLY_FRACTION < 1.0
