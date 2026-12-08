from datetime import datetime, timedelta, timezone

from features.pointintime import MatchRecord
from models.baselines.football_cards import build_card_stats, match_cards

TEAMS = ["Alpha", "Bravo", "Charlie", "Delta"]
START = datetime(2024, 1, 1, tzinfo=timezone.utc)


def _matches(n: int, with_cards: bool) -> list[MatchRecord]:
    matches = []
    date = START
    for i in range(n):
        home, away = TEAMS[i % 4], TEAMS[(i + 1) % 4]
        hg, ag = (i * 7) % 4, (i * 3 + 1) % 4
        hc, ac = ((i * 3) % 4 + 1, (i * 2) % 3 + 1) if with_cards else (None, None)
        matches.append(MatchRecord(
            date=date, home=home, away=away, home_goals=hg, away_goals=ag,
            home_cards=hc, away_cards=ac,
        ))
        date += timedelta(days=3)
    return matches


def test_build_card_stats_is_none_when_no_match_has_real_cards():
    matches = _matches(60, with_cards=False)
    assert build_card_stats(matches) is None


def test_build_card_stats_ignores_matches_with_no_real_cards():
    # a mix of real (ingested post-feature) and None (pre-existing, never backfilled) matches --
    # the None ones must simply be excluded, not crash or get treated as zero cards.
    scored = _matches(30, with_cards=True)
    unscored = _matches(30, with_cards=False)
    stats = build_card_stats(scored + unscored)

    assert stats is not None
    for team_stats in stats["teams"].values():
        assert team_stats["games"] <= 30  # never counts an unscored match


def test_match_cards_is_none_without_enough_real_card_history():
    matches = _matches(4, with_cards=True)  # below the default min_games=6
    stats = build_card_stats(matches)

    assert match_cards(stats, "Alpha", "Bravo") is None


def test_match_cards_returns_a_normalized_over_under_grid():
    matches = _matches(60, with_cards=True)
    stats = build_card_stats(matches)

    prediction = match_cards(stats, "Alpha", "Bravo")

    assert prediction is not None
    assert prediction["exp_home_cards"] > 0
    assert prediction["exp_away_cards"] > 0
    assert set(prediction["over_under"]) == {2.5, 3.5, 4.5, 5.5}
    for sides in prediction["over_under"].values():
        assert abs(sides["over"] + sides["under"] - 1.0) < 1e-9
    # a higher line can never be MORE likely to go over than a lower one
    lines = sorted(prediction["over_under"])
    overs = [prediction["over_under"][line]["over"] for line in lines]
    assert overs == sorted(overs, reverse=True)


def test_match_cards_is_none_for_an_unknown_team():
    matches = _matches(60, with_cards=True)
    stats = build_card_stats(matches)

    assert match_cards(stats, "Alpha", "Nobody FC") is None
