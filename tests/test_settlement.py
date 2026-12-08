from datetime import datetime, timedelta, timezone

from db.models import Fixture, OddsHistory, Pick, Result, Settlement
from scheduler.settlement import settle_pending_picks

SPORT = "football"
KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def _fixture(
    db, event_id="fd-1", home="Arsenal", away="Chelsea", home_score=2, away_score=1, kickoff=KICKOFF,
    home_corners=None, away_corners=None, home_cards=None, away_cards=None,
):
    fixture = Fixture(
        sport=SPORT, source="football_data", source_event_id=event_id,
        competition_code="PL", competition_name="Premier League",
        home_name=home, away_name=away, kickoff_utc=kickoff, status="FINISHED",
    )
    db.add(fixture)
    db.flush()
    db.add(Result(
        fixture_id=fixture.id, home_score=home_score, away_score=away_score,
        home_corners=home_corners, away_corners=away_corners,
        home_cards=home_cards, away_cards=away_cards,
    ))
    db.flush()
    return fixture


def _pick(db, event_id="fd-1", market="home_win", book_price=2.0, book_name="pinnacle", model_prob=0.55):
    pick = Pick(
        sport=SPORT, event_id=event_id, market=market, model_prob=model_prob,
        book_price=book_price, book_name=book_name, edge=0.05, kelly_stake=0.1, tier="free",
    )
    db.add(pick)
    db.flush()
    return pick


def test_settles_a_winning_home_win_pick(db):
    _fixture(db, home_score=2, away_score=1)
    pick = _pick(db, market="home_win", book_price=2.0)

    n = settle_pending_picks(db)

    assert n == 1
    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.hit is True
    assert settlement.profit_units == 1.0  # (2.0 - 1) * 1 unit staked


def test_settles_a_losing_away_win_pick(db):
    _fixture(db, home_score=2, away_score=1)
    pick = _pick(db, market="away_win", book_price=3.0)

    settle_pending_picks(db)

    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.hit is False
    assert settlement.profit_units == -1.0


def test_settles_btts_and_over_under_markets(db):
    _fixture(db, home_score=2, away_score=1)
    btts_pick = _pick(db, market="btts_yes", book_price=1.8)
    over_pick = _pick(db, market="over_2.5", book_price=1.9)
    under_pick = _pick(db, market="under_2.5", book_price=2.1)

    settle_pending_picks(db)

    assert db.query(Settlement).filter(Settlement.pick_id == btts_pick.id).one().hit is True
    assert db.query(Settlement).filter(Settlement.pick_id == over_pick.id).one().hit is True
    assert db.query(Settlement).filter(Settlement.pick_id == under_pick.id).one().hit is False


def test_settles_handicap_markets(db):
    _fixture(db, home_score=2, away_score=0)  # home wins by 2
    home_minus_1_5 = _pick(db, market="home_handicap_-1.5", book_price=1.9)  # covers: 2-1.5=0.5>0
    home_minus_2_5 = _pick(db, market="home_handicap_-2.5", book_price=2.1)  # misses: 2-2.5=-0.5<0
    away_plus_1_5 = _pick(db, market="away_handicap_1.5", book_price=2.0)    # misses: -2+1.5=-0.5<0
    away_plus_2_5 = _pick(db, market="away_handicap_2.5", book_price=1.95)   # covers: -2+2.5=0.5>0

    settle_pending_picks(db)

    assert db.query(Settlement).filter(Settlement.pick_id == home_minus_1_5.id).one().hit is True
    assert db.query(Settlement).filter(Settlement.pick_id == home_minus_2_5.id).one().hit is False
    assert db.query(Settlement).filter(Settlement.pick_id == away_plus_1_5.id).one().hit is False
    assert db.query(Settlement).filter(Settlement.pick_id == away_plus_2_5.id).one().hit is True


def test_settles_corners_and_cards_markets(db):
    _fixture(db, home_score=2, away_score=1, home_corners=7, away_corners=3, home_cards=2, away_cards=1)
    corners_over = _pick(db, market="corners_over_9.5", book_price=1.9)  # total=10 -> over hits
    corners_under = _pick(db, market="corners_under_9.5", book_price=1.9)  # misses
    cards_over = _pick(db, market="cards_over_3.5", book_price=1.9)  # total=3 -> over misses
    cards_under = _pick(db, market="cards_under_3.5", book_price=1.9)  # hits

    settle_pending_picks(db)

    assert db.query(Settlement).filter(Settlement.pick_id == corners_over.id).one().hit is True
    assert db.query(Settlement).filter(Settlement.pick_id == corners_under.id).one().hit is False
    assert db.query(Settlement).filter(Settlement.pick_id == cards_over.id).one().hit is False
    assert db.query(Settlement).filter(Settlement.pick_id == cards_under.id).one().hit is True


def test_corners_and_cards_picks_are_left_unsettled_when_the_real_count_has_not_arrived(db):
    # fixture finished (home_score/away_score known) but api_football.py hasn't populated
    # home_corners/away_corners/home_cards/away_cards yet -- must be skipped, not graded wrong,
    # and retried on a later settlement tick (see _market_hit's own docstring).
    _fixture(db, home_score=2, away_score=1)
    _pick(db, market="corners_over_9.5", book_price=1.9)
    _pick(db, market="cards_over_3.5", book_price=1.9)

    n = settle_pending_picks(db)

    assert n == 0
    assert db.query(Settlement).count() == 0


def test_clv_is_computed_for_a_corners_pick_when_a_closing_price_was_captured(db):
    _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea", home_score=2, away_score=1,
              home_corners=7, away_corners=3)
    pick = _pick(db, event_id="fd-1", market="corners_over_9.5", book_price=2.0, book_name="pinnacle")
    db.add_all([
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Arsenal", price=1.8, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Draw", price=3.5, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Chelsea", price=4.0, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="alternate_totals_corners",
                    outcome="Over 9.5", price=1.95, observed_at=KICKOFF - timedelta(hours=1)),
    ])
    db.flush()

    settle_pending_picks(db)

    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.closing_price == 1.95
    assert settlement.clv == (1 / 1.95) - (1 / 2.0)


def test_clv_is_computed_for_a_cards_pick_when_a_closing_price_was_captured(db):
    _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea", home_score=2, away_score=1,
              home_cards=2, away_cards=1)
    pick = _pick(db, event_id="fd-1", market="cards_under_3.5", book_price=2.0, book_name="pinnacle")
    db.add_all([
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Arsenal", price=1.8, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Draw", price=3.5, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Chelsea", price=4.0, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="alternate_totals_cards",
                    outcome="Under 3.5", price=2.05, observed_at=KICKOFF - timedelta(hours=1)),
    ])
    db.flush()

    settle_pending_picks(db)

    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.closing_price == 2.05
    assert settlement.clv == (1 / 2.05) - (1 / 2.0)


def test_clv_is_computed_for_a_handicap_pick_when_a_closing_price_was_captured(db):
    _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea", home_score=2, away_score=0)
    pick = _pick(db, event_id="fd-1", market="home_handicap_-1.5", book_price=2.0, book_name="pinnacle")
    db.add_all([
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Arsenal", price=1.8, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Draw", price=3.5, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Chelsea", price=4.0, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="spreads",
                    outcome="Arsenal -1.5", price=1.9, observed_at=KICKOFF - timedelta(hours=1)),
    ])
    db.flush()

    settle_pending_picks(db)

    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.closing_price == 1.9
    assert settlement.clv == (1 / 1.9) - (1 / 2.0)


def test_clv_is_computed_when_a_closing_price_was_captured(db):
    _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea", home_score=2, away_score=1)
    pick = _pick(db, event_id="fd-1", market="home_win", book_price=2.0, book_name="pinnacle")
    db.add_all([
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Arsenal", price=1.8, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Draw", price=3.5, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Chelsea", price=4.0, observed_at=KICKOFF - timedelta(hours=1)),
    ])
    db.flush()

    settle_pending_picks(db)

    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.closing_price == 1.8
    # pick taken at 2.0 (book_implied=0.5), closing at 1.8 (closing_implied=0.5556) -> the market
    # shortened after the pick was taken -- positive CLV (closing_implied - book_implied).
    assert settlement.clv > 0
    assert settlement.clv == (1 / 1.8) - (1 / 2.0)


def test_clv_is_computed_for_a_totals_pick_when_a_closing_price_was_captured(db):
    _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea", home_score=2, away_score=1)
    pick = _pick(db, event_id="fd-1", market="over_2.5", book_price=2.0, book_name="pinnacle")
    db.add_all([
        # h2h rows are still needed too -- find_event_id only ever links on the h2h market
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Arsenal", price=1.8, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Draw", price=3.5, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="h2h",
                    outcome="Chelsea", price=4.0, observed_at=KICKOFF - timedelta(hours=1)),
        OddsHistory(sport=SPORT, event_id="evt-1", bookmaker="pinnacle", market="totals",
                    outcome="Over 2.5", price=1.9, observed_at=KICKOFF - timedelta(hours=1)),
    ])
    db.flush()

    settle_pending_picks(db)

    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.closing_price == 1.9
    assert settlement.clv == (1 / 1.9) - (1 / 2.0)


def test_clv_is_none_when_no_closing_price_was_captured(db):
    _fixture(db, home_score=2, away_score=1)
    pick = _pick(db, market="home_win", book_price=2.0)

    settle_pending_picks(db)

    settlement = db.query(Settlement).filter(Settlement.pick_id == pick.id).one()
    assert settlement.closing_price is None
    assert settlement.clv is None


def test_already_settled_picks_are_not_settled_again(db):
    _fixture(db, home_score=2, away_score=1)
    _pick(db, market="home_win", book_price=2.0)

    first = settle_pending_picks(db)
    second = settle_pending_picks(db)

    assert first == 1
    assert second == 0
    assert db.query(Settlement).count() == 1


def test_unrecognized_market_is_skipped_not_crashed(db):
    _fixture(db, home_score=2, away_score=1)
    _pick(db, market="total_corners_over_9.5", book_price=2.0)

    n = settle_pending_picks(db)

    assert n == 0
    assert db.query(Settlement).count() == 0


def test_pick_with_no_matching_fixture_is_simply_not_settled_yet(db):
    _pick(db, event_id="unknown-fixture", market="home_win", book_price=2.0)
    n = settle_pending_picks(db)
    assert n == 0
