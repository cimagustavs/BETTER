from datetime import datetime, timedelta, timezone

from config import set_value
from db.models import Fixture, OddsHistory, Pick, Result
from features.pointintime import MatchRecord
from models import registry
from models.baselines import football_poisson_elo
from features import football as football_features
from scheduler.picks import generate_picks_for_upcoming

SPORT = "football"
COMP = "PL"
TEAMS = ["Alpha", "Bravo", "Charlie", "Delta"]
HISTORY_START = datetime(2024, 1, 1, tzinfo=timezone.utc)


def _gen_history(n: int = 60) -> list[MatchRecord]:
    matches = []
    date = HISTORY_START
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1) % 4]
        hg, ag = (i * 7) % 4, (i * 3 + 1) % 4
        matches.append(MatchRecord(date=date, home=home, away=away, home_goals=hg, away_goals=ag))
        date += timedelta(days=3)
    return matches


def _insert_history(db, matches: list[MatchRecord]) -> None:
    for i, m in enumerate(matches):
        fixture = Fixture(
            sport=SPORT, source="football_data", source_event_id=f"hist-{i}",
            competition_code=COMP, competition_name="Premier League",
            home_name=m.home, away_name=m.away, kickoff_utc=m.date, status="FINISHED",
        )
        db.add(fixture)
        db.flush()
        db.add(Result(
            fixture_id=fixture.id, home_score=m.home_goals, away_score=m.away_goals,
            home_corners=m.home_corners, away_corners=m.away_corners,
            home_cards=m.home_cards, away_cards=m.away_cards,
        ))
    db.flush()


def _gen_history_with_corners_and_cards(n: int = 60) -> list[MatchRecord]:
    # same shape as _gen_history, plus real corners/cards counts so models/live.py actually
    # produces non-None corners_over_under/cards_over_under predictions to generate candidates from.
    matches = []
    date = HISTORY_START
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1) % 4]
        hg, ag = (i * 7) % 4, (i * 3 + 1) % 4
        hcorner, acorner = (i * 5) % 8 + 4, (i * 2) % 6 + 3
        hcard, acard = (i * 3) % 4 + 1, (i * 2) % 3 + 1
        matches.append(MatchRecord(
            date=date, home=home, away=away, home_goals=hg, away_goals=ag,
            home_corners=hcorner, away_corners=acorner, home_cards=hcard, away_cards=acard,
        ))
        date += timedelta(days=3)
    return matches


def _promote_poisson_champion(db, alpha: float = 0.3, competition_code: str = COMP):
    model = registry.register_model(
        db, sport=SPORT, family="poisson_elo_form", competition_code=competition_code, version="v1",
        metrics={"calibration_alpha": alpha},
    )
    registry.promote(db, model)
    return model


def _upcoming_fixture(db, home="Alpha", away="Bravo", event_id="upcoming-1", hours_to_kickoff=1.0):
    kickoff = datetime.now(timezone.utc) + timedelta(hours=hours_to_kickoff)
    fixture = Fixture(
        sport=SPORT, source="football_data", source_event_id=event_id,
        competition_code=COMP, competition_name="Premier League",
        home_name=home, away_name=away, kickoff_utc=kickoff, status="SCHEDULED",
    )
    db.add(fixture)
    db.flush()
    return fixture


def _generous_odds(db, home: str, away: str, price: float = 100.0):
    # a price this long makes every outcome's implied probability tiny, so whichever outcome the
    # model likes best will clear any realistic min_edge -- deterministic regardless of the exact
    # probabilities the ensemble produces for this particular team pairing.
    now = datetime.now(timezone.utc)
    for outcome in (home, "Draw", away):
        db.add(OddsHistory(
            sport=SPORT, event_id="odds-evt-1", bookmaker="pinnacle", market="h2h",
            outcome=outcome, price=price, observed_at=now,
        ))
    db.flush()


def _generous_btts_odds(db, price: float = 100.0):
    now = datetime.now(timezone.utc)
    for outcome in ("Yes", "No"):
        db.add(OddsHistory(
            sport=SPORT, event_id="odds-evt-1", bookmaker="pinnacle", market="btts",
            outcome=outcome, price=price, observed_at=now,
        ))
    db.flush()


def _generous_totals_odds(db, line: float = 2.5, price: float = 100.0):
    now = datetime.now(timezone.utc)
    for outcome in (f"Over {line:g}", f"Under {line:g}"):
        db.add(OddsHistory(
            sport=SPORT, event_id="odds-evt-1", bookmaker="pinnacle", market="totals",
            outcome=outcome, price=price, observed_at=now,
        ))
    db.flush()


def _generous_handicap_odds(db, home: str, away: str, line: float = 0.5, price: float = 100.0):
    now = datetime.now(timezone.utc)
    for outcome in (f"{home} {-line:+g}", f"{away} {line:+g}"):
        db.add(OddsHistory(
            sport=SPORT, event_id="odds-evt-1", bookmaker="pinnacle", market="spreads",
            outcome=outcome, price=price, observed_at=now,
        ))
    db.flush()


def _generous_corners_odds(db, lines=(8.5, 9.5, 10.5, 11.5), price: float = 100.0):
    now = datetime.now(timezone.utc)
    for line in lines:
        for outcome in (f"Over {line:g}", f"Under {line:g}"):
            db.add(OddsHistory(
                sport=SPORT, event_id="odds-evt-1", bookmaker="pinnacle",
                market="alternate_totals_corners", outcome=outcome, price=price, observed_at=now,
            ))
    db.flush()


def _generous_cards_odds(db, lines=(2.5, 3.5, 4.5, 5.5), price: float = 100.0):
    now = datetime.now(timezone.utc)
    for line in lines:
        for outcome in (f"Over {line:g}", f"Under {line:g}"):
            db.add(OddsHistory(
                sport=SPORT, event_id="odds-evt-1", bookmaker="pinnacle",
                market="alternate_totals_cards", outcome=outcome, price=price, observed_at=now,
            ))
    db.flush()


def test_generates_a_pick_when_a_real_edge_clears_the_threshold(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    assert len(created) == 1
    pick = db.query(Pick).one()
    assert pick.sport == SPORT
    assert pick.event_id == "upcoming-1"
    assert pick.market in ("home_win", "draw", "away_win")
    assert pick.book_price == 100.0
    assert pick.edge > 0
    assert 0 < pick.kelly_stake <= 0.05  # default Kelly cap
    assert pick.tier in ("free", "silver", "gold")


def test_skips_when_there_is_no_poisson_champion(db):
    history = _gen_history()
    _insert_history(db, history)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    assert created == []
    assert db.query(Pick).count() == 0


def test_another_competitions_champion_does_not_generate_picks_for_this_one(db):
    """The exact production risk the competition_code column fixes: PL having a champion must
    never let a OTHER competition (here "PD", no champion of its own yet) generate picks."""
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3, competition_code="PL")  # only PL has a champion
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code="PD")

    assert created == []
    assert db.query(Pick).count() == 0


def test_skips_fixtures_outside_the_lead_window(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db)
    _upcoming_fixture(db, hours_to_kickoff=10.0)  # default lead window is 2h
    _generous_odds(db, "Alpha", "Bravo")

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    assert created == []


def test_skips_when_edge_is_below_the_admin_configured_minimum(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    set_value(db, "min_edge", "0.99", updated_by="test")

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    assert created == []
    assert db.query(Pick).count() == 0


def test_an_existing_pick_on_one_market_does_not_block_pricing_a_different_market(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")  # h2h only -- no real btts/totals price exists
    db.add(Pick(
        sport=SPORT, event_id="upcoming-1", market="btts_yes", model_prob=0.3,
        book_price=1.5, book_name="pinnacle", edge=0.0, kelly_stake=0.0, tier="free",
    ))
    db.flush()

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    # the pre-existing btts_yes pick doesn't stop the h2h market from still getting priced
    assert len(created) == 1
    assert created[0].market in ("home_win", "draw", "away_win")
    assert db.query(Pick).count() == 2


def test_an_existing_pick_on_the_same_market_blocks_only_that_market(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")

    stats = football_features.build_team_stats(history)
    expected = football_poisson_elo.match_probabilities(stats, "Alpha", "Bravo", calibration_alpha=0.3)
    options = {"home_win": expected["home_win"], "draw": expected["draw"], "away_win": expected["away_win"]}
    expected_market = max(options, key=options.get)
    db.add(Pick(
        sport=SPORT, event_id="upcoming-1", market=expected_market, model_prob=0.3,
        book_price=3.0, book_name="pinnacle", edge=0.0, kelly_stake=0.0, tier="free",
    ))
    db.flush()

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    # no other market has a real price seeded, so nothing else gets priced either
    assert created == []
    assert db.query(Pick).count() == 1  # still just the pre-existing one


def test_generates_independent_picks_for_h2h_totals_and_btts_when_all_clear_edge(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    _generous_btts_odds(db)
    for line in (1.5, 2.5, 3.5):
        _generous_totals_odds(db, line=line)

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    # one h2h pick + one btts pick + one pick per over/under line -- every market independently
    # cleared min_edge thanks to the absurdly long (100.0) prices _generous_* seeds.
    assert len(created) == 5
    markets = [pick.market for pick in created]
    assert len(set(markets)) == 5  # Pick's own (sport, event_id, market) uniqueness holds
    assert sum(m in ("home_win", "draw", "away_win") for m in markets) == 1
    assert sum(m in ("btts_yes", "btts_no") for m in markets) == 1
    assert sum(m.startswith("over_") or m.startswith("under_") for m in markets) == 3


def test_generates_independent_picks_including_handicap_when_all_clear_edge(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    _generous_btts_odds(db)
    for line in (1.5, 2.5, 3.5):
        _generous_totals_odds(db, line=line)
    for line in (0.5, 1.5, 2.5):
        _generous_handicap_odds(db, "Alpha", "Bravo", line=line)

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    # the 5 from h2h/btts/totals (see the h2h+totals+btts test above) plus one per handicap line
    assert len(created) == 8
    markets = [pick.market for pick in created]
    assert len(set(markets)) == 8
    assert sum(m.startswith("home_handicap_") or m.startswith("away_handicap_") for m in markets) == 3


def test_handicap_pick_market_and_prob_match_the_poisson_elo_champions_own_numbers(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")  # h2h odds too, so the h2h market doesn't also compete
    _generous_handicap_odds(db, "Alpha", "Bravo", line=0.5)

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)
    handicap_picks = [p for p in created if "handicap" in p.market]
    assert len(handicap_picks) == 1
    pick = handicap_picks[0]

    stats = football_features.build_team_stats(history)
    expected = football_poisson_elo.match_probabilities(stats, "Alpha", "Bravo", calibration_alpha=0.3)
    sides = expected["handicap"][0.5]
    if sides["home"] >= sides["away"]:
        assert pick.market == "home_handicap_-0.5"
        assert pick.model_prob == sides["home"]
    else:
        assert pick.market == "away_handicap_0.5"
        assert pick.model_prob == sides["away"]


def test_respects_the_drift_monitors_pause_flag(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    set_value(db, "picks_paused", "True", updated_by="test")

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    assert created == []
    assert db.query(Pick).count() == 0


def test_tier_is_gold_when_model_prob_clears_the_configured_gold_threshold(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    # whatever the model's top probability actually is, 0.0 clears it -- forces "gold"
    set_value(db, "gold_confidence_threshold", "0.0", updated_by="test")

    generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    assert db.query(Pick).one().tier == "gold"


def test_tier_is_free_when_model_prob_cannot_clear_either_threshold(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    # no real probability can reach above 1.0 -- forces "free" regardless of the actual model_prob
    set_value(db, "gold_confidence_threshold", "1.01", updated_by="test")
    set_value(db, "silver_confidence_threshold", "1.01", updated_by="test")

    generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    assert db.query(Pick).one().tier == "free"


def test_generates_independent_picks_for_corners_and_cards_when_data_and_odds_exist(db):
    history = _gen_history_with_corners_and_cards()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    _generous_corners_odds(db)
    _generous_cards_odds(db)

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    # 1 h2h + one per corners line (4) + one per cards line (4)
    assert len(created) == 9
    markets = [pick.market for pick in created]
    assert len(set(markets)) == 9
    assert sum(m.startswith("corners_over_") or m.startswith("corners_under_") for m in markets) == 4
    assert sum(m.startswith("cards_over_") or m.startswith("cards_under_") for m in markets) == 4


def test_skips_corners_and_cards_when_no_real_count_history_exists_yet(db):
    # the default _gen_history has no real corners/cards counts -- models/live.py must return
    # None for both, so even with generous odds seeded no corners/cards candidates are produced.
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")
    _generous_corners_odds(db)
    _generous_cards_odds(db)

    created = generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)

    markets = [pick.market for pick in created]
    assert not any(m.startswith("corners_") or m.startswith("cards_") for m in markets)


def test_model_prob_and_market_match_the_poisson_elo_champions_own_best_outcome(db):
    history = _gen_history()
    _insert_history(db, history)
    _promote_poisson_champion(db, alpha=0.3)
    _upcoming_fixture(db)
    _generous_odds(db, "Alpha", "Bravo")

    generate_picks_for_upcoming(db, sport=SPORT, competition_code=COMP)
    pick = db.query(Pick).one()

    stats = football_features.build_team_stats(history)
    expected = football_poisson_elo.match_probabilities(stats, "Alpha", "Bravo", calibration_alpha=0.3)
    options = {"home_win": expected["home_win"], "draw": expected["draw"], "away_win": expected["away_win"]}
    expected_market = max(options, key=options.get)

    assert pick.market == expected_market
    assert pick.model_prob == options[expected_market]
