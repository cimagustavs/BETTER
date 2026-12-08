from datetime import datetime, timedelta, timezone

from db.models import OddsHistory
from models.ev import best_price, check_edge, implied_prob

SPORT = "football"
KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def _odds(db, event_id="evt-1", bookmaker="pinnacle", outcome="Arsenal", price=2.0,
          observed_at=KICKOFF - timedelta(hours=1), market="h2h", sport=SPORT):
    db.add(OddsHistory(
        sport=sport, event_id=event_id, bookmaker=bookmaker, market=market,
        outcome=outcome, price=price, observed_at=observed_at,
    ))
    db.flush()


def test_implied_prob_is_the_inverse_of_decimal_odds():
    assert implied_prob(2.0) == 0.5
    assert implied_prob(4.0) == 0.25


def test_best_price_is_none_for_a_market_odds_history_has_no_concept_of():
    # asian handicap/spreads aren't ingested at all (deliberately out of scope for now) -- this
    # must short-circuit before ever touching db, which is why db=None is safe to pass here.
    assert best_price(db=None, sport=SPORT, home_name="Arsenal", away_name="Chelsea",
                       kickoff_utc=KICKOFF, market="asian_handicap_home") is None


def test_best_price_is_none_when_the_fixture_has_no_linked_odds_event(db):
    assert best_price(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "home_win") is None


def test_best_price_is_none_when_linked_but_no_price_observed_for_that_outcome(db):
    # event is linkable (home+away both present) but only Draw/away prices exist
    _odds(db, outcome="Draw", price=3.5)
    _odds(db, outcome="Chelsea", price=4.0)

    assert best_price(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "home_win") is None


def test_best_price_picks_the_highest_across_bookmakers(db):
    _odds(db, bookmaker="pinnacle", outcome="Arsenal", price=1.9)
    _odds(db, bookmaker="draftkings", outcome="Arsenal", price=2.1)
    _odds(db, bookmaker="fanduel", outcome="Arsenal", price=2.0)
    # need draw/away outcomes too so the event is resolvable as a home/away pair
    _odds(db, bookmaker="pinnacle", outcome="Draw", price=3.5)
    _odds(db, bookmaker="pinnacle", outcome="Chelsea", price=4.0)

    price = best_price(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "home_win")

    assert price is not None
    assert price.price == 2.1
    assert price.bookmaker == "draftkings"


def test_best_price_uses_each_bookmakers_most_recent_observation(db):
    # pinnacle moved its price -- only the later one should count
    _odds(db, bookmaker="pinnacle", outcome="Arsenal", price=2.5,
          observed_at=KICKOFF - timedelta(hours=3))
    _odds(db, bookmaker="pinnacle", outcome="Arsenal", price=1.8,
          observed_at=KICKOFF - timedelta(hours=1))
    _odds(db, bookmaker="pinnacle", outcome="Draw", price=3.5)
    _odds(db, bookmaker="pinnacle", outcome="Chelsea", price=4.0)

    price = best_price(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "home_win")

    assert price.price == 1.8


def test_best_price_resolves_a_totals_line(db):
    _odds(db, outcome="Over 2.5", price=1.9, market="totals")
    _odds(db, outcome="Under 2.5", price=1.95, market="totals")
    # h2h rows are still needed too -- find_event_id only ever links on the h2h market
    _odds(db, outcome="Arsenal", price=2.0)
    _odds(db, outcome="Draw", price=3.5)
    _odds(db, outcome="Chelsea", price=4.0)

    price = best_price(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "over_2.5")

    assert price is not None
    assert price.price == 1.9
    assert price.bookmaker == "pinnacle"


def test_best_price_resolves_btts(db):
    _odds(db, outcome="Yes", price=1.8, market="btts")
    _odds(db, outcome="Arsenal", price=2.0)
    _odds(db, outcome="Draw", price=3.5)
    _odds(db, outcome="Chelsea", price=4.0)

    price = best_price(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "btts_yes")

    assert price is not None
    assert price.price == 1.8


def test_check_edge_is_none_when_there_is_no_price_to_check_against(db):
    assert check_edge(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "home_win", model_prob=0.6) is None


def test_check_edge_computes_model_prob_minus_market_implied_prob(db):
    _odds(db, bookmaker="pinnacle", outcome="Arsenal", price=2.0)
    _odds(db, bookmaker="pinnacle", outcome="Draw", price=3.5)
    _odds(db, bookmaker="pinnacle", outcome="Chelsea", price=4.0)

    result = check_edge(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "home_win", model_prob=0.6)

    assert result is not None
    assert result.book_price == 2.0
    assert result.book_name == "pinnacle"
    assert result.model_prob == 0.6
    assert result.edge == 0.6 - 0.5


def test_check_edge_can_be_negative_when_the_model_likes_it_less_than_the_market(db):
    _odds(db, bookmaker="pinnacle", outcome="Arsenal", price=2.0)  # implies 0.5
    _odds(db, bookmaker="pinnacle", outcome="Draw", price=3.5)
    _odds(db, bookmaker="pinnacle", outcome="Chelsea", price=4.0)

    result = check_edge(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "home_win", model_prob=0.4)

    assert result.edge < 0
    assert result.edge == 0.4 - 0.5


def test_check_edge_works_for_a_totals_market(db):
    _odds(db, outcome="Over 2.5", price=2.0, market="totals")
    _odds(db, outcome="Arsenal", price=2.0)
    _odds(db, outcome="Draw", price=3.5)
    _odds(db, outcome="Chelsea", price=4.0)

    result = check_edge(db, SPORT, "Arsenal", "Chelsea", KICKOFF, "over_2.5", model_prob=0.6)

    assert result is not None
    assert result.market == "over_2.5"
    assert result.edge == 0.6 - 0.5
