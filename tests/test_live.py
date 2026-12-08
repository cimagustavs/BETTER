from datetime import datetime, timedelta, timezone

from db.models import Fixture, Result
from features.pointintime import MatchRecord
from models import registry
from models.baselines import football_logreg, football_poisson_elo
from models.live import predict_live_match

SPORT = "football"
COMP = "PL"
TEAMS = ["Alpha", "Bravo", "Charlie", "Delta"]


def _gen_matches(n: int, start=datetime(2024, 1, 1, tzinfo=timezone.utc)) -> list[MatchRecord]:
    matches = []
    date = start
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1) % 4]
        hg, ag = (i * 7) % 4, (i * 3 + 1) % 4
        matches.append(MatchRecord(date=date, home=home, away=away, home_goals=hg, away_goals=ag))
        date += timedelta(days=3)
    return matches


def _insert(db, matches: list[MatchRecord], competition_code: str = COMP) -> None:
    for i, m in enumerate(matches):
        fixture = Fixture(
            sport=SPORT, source="football_data", source_event_id=f"fd-{competition_code}-{i}",
            competition_code=competition_code, competition_name="Premier League",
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


def _gen_matches_with_corners(n: int, start=datetime(2024, 1, 1, tzinfo=timezone.utc)) -> list[MatchRecord]:
    matches = []
    date = start
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1) % 4]
        hg, ag = (i * 7) % 4, (i * 3 + 1) % 4
        hc, ac = (i * 5) % 8 + 4, (i * 2) % 6 + 3
        matches.append(MatchRecord(
            date=date, home=home, away=away, home_goals=hg, away_goals=ag,
            home_corners=hc, away_corners=ac,
        ))
        date += timedelta(days=3)
    return matches


def _gen_matches_with_cards(n: int, start=datetime(2024, 1, 1, tzinfo=timezone.utc)) -> list[MatchRecord]:
    matches = []
    date = start
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1) % 4]
        hg, ag = (i * 7) % 4, (i * 3 + 1) % 4
        hc, ac = (i * 3) % 4 + 1, (i * 2) % 3 + 1
        matches.append(MatchRecord(
            date=date, home=home, away=away, home_goals=hg, away_goals=ag,
            home_cards=hc, away_cards=ac,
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


def _promote_logreg_champion(db, matches: list[MatchRecord], tmp_path, competition_code: str = COMP):
    fitted = football_logreg.fit(matches)
    path = str(tmp_path / "logreg.pkl")
    football_logreg.save(fitted, path)
    model = registry.register_model(
        db, sport=SPORT, family="logreg", competition_code=competition_code, version="v1", metrics={},
        artifact_path=path,
    )
    registry.promote(db, model)
    return model


AS_OF = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(days=3 * 60 + 3)


def test_returns_none_without_any_poisson_champion(db):
    matches = _gen_matches(60)
    _insert(db, matches)

    assert predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF) is None


def test_returns_none_when_a_team_has_too_little_history(db):
    matches = _gen_matches(60)
    _insert(db, matches)
    _promote_poisson_champion(db)

    assert predict_live_match(db, COMP, "Alpha", "Nobody FC", as_of=AS_OF) is None


def test_poisson_only_prediction_when_no_logreg_champion_exists(db):
    matches = _gen_matches(60)
    _insert(db, matches)
    _promote_poisson_champion(db, alpha=0.3)

    pred = predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF)

    assert pred is not None
    assert pred.models_combined == ("poisson_elo_form",)
    assert abs(pred.home_win + pred.draw + pred.away_win - 1.0) < 1e-6
    assert pred.btts_yes is not None
    assert len(pred.top_scorelines) == 3
    assert set(pred.over_under) == {1.5, 2.5, 3.5}
    assert set(pred.handicap) == {0.5, 1.5, 2.5}
    for sides in pred.handicap.values():
        assert abs(sides["home"] + sides["away"] - 1.0) < 1e-9
    assert pred.corners_over_under is None  # no real corner data ingested for any of these matches
    assert pred.cards_over_under is None  # no real card data ingested for any of these matches


def test_combines_poisson_and_logreg_when_both_have_champions(db, tmp_path):
    matches = _gen_matches(60)
    _insert(db, matches)
    _promote_poisson_champion(db, alpha=0.3)
    _promote_logreg_champion(db, matches, tmp_path)

    pred = predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF)

    assert pred is not None
    assert pred.models_combined == ("poisson_elo_form", "logreg")
    assert abs(pred.home_win + pred.draw + pred.away_win - 1.0) < 1e-6


def test_logreg_champion_with_missing_artifact_file_is_skipped_not_crashed(db, tmp_path):
    matches = _gen_matches(60)
    _insert(db, matches)
    _promote_poisson_champion(db, alpha=0.3)
    missing_path = str(tmp_path / "does-not-exist.pkl")
    model = registry.register_model(db, sport=SPORT, family="logreg", version="v1", metrics={}, artifact_path=missing_path)
    registry.promote(db, model)

    pred = predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF)

    assert pred is not None
    assert pred.models_combined == ("poisson_elo_form",)


def test_combined_result_matches_combine_1x2_of_both_models_own_numbers(db, tmp_path):
    from features import football as football_features
    from models.combined import combine_1x2

    matches = _gen_matches(60)
    _insert(db, matches)
    _promote_poisson_champion(db, alpha=0.3)
    _promote_logreg_champion(db, matches, tmp_path)

    pred = predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF)

    stats = football_features.build_team_stats(matches)
    poisson_pred = football_poisson_elo.match_probabilities(stats, "Alpha", "Bravo", calibration_alpha=0.3)
    logreg_fitted = football_logreg.load(registry.get_champion(db, SPORT, "logreg", COMP).artifact_path)
    logreg_probs = football_logreg.predict_match(matches, logreg_fitted, "Alpha", "Bravo", AS_OF)

    expected = combine_1x2(
        (poisson_pred["home_win"], poisson_pred["draw"], poisson_pred["away_win"]),
        (logreg_probs["H"], logreg_probs["D"], logreg_probs["A"]),
    )
    assert (pred.home_win, pred.draw, pred.away_win) == expected


def test_handicap_matches_the_poisson_elo_champions_own_numbers(db):
    matches = _gen_matches(60)
    _insert(db, matches)
    _promote_poisson_champion(db, alpha=0.3)

    pred = predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF)

    from features import football as football_features
    stats = football_features.build_team_stats(matches)
    poisson_pred = football_poisson_elo.match_probabilities(stats, "Alpha", "Bravo", calibration_alpha=0.3)
    assert pred.handicap == poisson_pred["handicap"]


def test_corners_over_under_is_populated_once_real_corner_data_exists(db):
    matches = _gen_matches_with_corners(60)
    _insert(db, matches)
    _promote_poisson_champion(db, alpha=0.3)

    pred = predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF)

    assert pred is not None
    assert pred.corners_over_under is not None
    assert set(pred.corners_over_under) == {8.5, 9.5, 10.5, 11.5}
    for sides in pred.corners_over_under.values():
        assert abs(sides["over"] + sides["under"] - 1.0) < 1e-9


def test_a_competitions_own_champion_is_not_used_for_a_different_competition(db):
    """The exact production risk this feature fixes: before `competition_code` existed on
    MLModel, there was only ONE global poisson_elo_form champion -- a second competition's
    prediction would have silently used PL's fitted parameters on its own stats."""
    pl_matches = _gen_matches(60)
    _insert(db, pl_matches, competition_code="PL")
    _promote_poisson_champion(db, alpha=0.3, competition_code="PL")

    pd_matches = _gen_matches(60)
    _insert(db, pd_matches, competition_code="PD")
    # No champion registered for PD yet.

    assert predict_live_match(db, "PD", "Alpha", "Bravo", as_of=AS_OF) is None
    assert predict_live_match(db, "PL", "Alpha", "Bravo", as_of=AS_OF) is not None


def test_each_competition_gets_its_own_independent_prediction(db):
    pl_matches = _gen_matches(60)
    _insert(db, pl_matches, competition_code="PL")
    _promote_poisson_champion(db, alpha=0.3, competition_code="PL")

    pd_matches = _gen_matches(60)
    _insert(db, pd_matches, competition_code="PD")
    _promote_poisson_champion(db, alpha=0.5, competition_code="PD")

    pl_pred = predict_live_match(db, "PL", "Alpha", "Bravo", as_of=AS_OF)
    pd_pred = predict_live_match(db, "PD", "Alpha", "Bravo", as_of=AS_OF)

    assert pl_pred is not None and pd_pred is not None
    assert registry.get_champion(db, SPORT, "poisson_elo_form", "PL").metrics["calibration_alpha"] == 0.3
    assert registry.get_champion(db, SPORT, "poisson_elo_form", "PD").metrics["calibration_alpha"] == 0.5


def test_cards_over_under_is_populated_once_real_card_data_exists(db):
    matches = _gen_matches_with_cards(60)
    _insert(db, matches)
    _promote_poisson_champion(db, alpha=0.3)

    pred = predict_live_match(db, COMP, "Alpha", "Bravo", as_of=AS_OF)

    assert pred is not None
    assert pred.cards_over_under is not None
    assert set(pred.cards_over_under) == {2.5, 3.5, 4.5, 5.5}
    for sides in pred.cards_over_under.values():
        assert abs(sides["over"] + sides["under"] - 1.0) < 1e-9
