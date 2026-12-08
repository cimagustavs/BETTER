from datetime import datetime, timezone

import pytest

from bot.formatting import (
    DISCLAIMER,
    BetslipLeg,
    combine_betslip,
    format_betslip_embed,
    format_match_embed,
    format_model_embed,
    format_pick_embed,
    format_recap_embed,
    format_record_embed,
    market_label,
)
from bot.recap import RecapStats
from models.live import LivePrediction

KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def test_market_label_covers_h2h_and_btts():
    assert market_label("home_win", "Arsenal", "Chelsea") == "Arsenal to win"
    assert market_label("draw", "Arsenal", "Chelsea") == "Draw"
    assert market_label("away_win", "Arsenal", "Chelsea") == "Chelsea to win"
    assert market_label("btts_yes", "Arsenal", "Chelsea") == "Both teams to score: Yes"


def test_market_label_formats_a_totals_line():
    assert market_label("over_2.5", "Arsenal", "Chelsea") == "Over 2.5 goals"
    assert market_label("under_1.5", "Arsenal", "Chelsea") == "Under 1.5 goals"


def test_market_label_formats_a_handicap_line():
    assert market_label("home_handicap_-1.5", "Arsenal", "Chelsea") == "Arsenal -1.5"
    assert market_label("away_handicap_1.5", "Arsenal", "Chelsea") == "Chelsea +1.5"


def test_market_label_formats_corners_and_cards_lines():
    assert market_label("corners_over_9.5", "Arsenal", "Chelsea") == "Over 9.5 corners"
    assert market_label("corners_under_10.5", "Arsenal", "Chelsea") == "Under 10.5 corners"
    assert market_label("cards_over_3.5", "Arsenal", "Chelsea") == "Over 3.5 cards"
    assert market_label("cards_under_4.5", "Arsenal", "Chelsea") == "Under 4.5 cards"


def test_format_pick_embed_includes_the_disclaimer_and_key_numbers():
    embed = format_pick_embed(
        competition_name="Premier League", home_team="Arsenal", away_team="Chelsea",
        kickoff_utc=KICKOFF, market="home_win", model_prob=0.6, book_price=2.0,
        book_name="pinnacle", edge=0.1, kelly_stake=0.025, tier="gold",
    )
    assert embed["footer"]["text"] == DISCLAIMER
    pick_field = embed["fields"][0]["value"]
    assert "Arsenal to win" in pick_field
    assert "60.0%" in pick_field
    assert "2.00" in pick_field
    assert "pinnacle" in pick_field
    stake_field = embed["fields"][1]["value"]
    assert "2.50%" in stake_field


def test_format_pick_embed_uses_tier_color():
    gold = format_pick_embed(
        competition_name="PL", home_team="A", away_team="B", kickoff_utc=KICKOFF,
        market="draw", model_prob=0.3, book_price=3.5, book_name="x", edge=0.01,
        kelly_stake=0.01, tier="gold",
    )
    free = format_pick_embed(
        competition_name="PL", home_team="A", away_team="B", kickoff_utc=KICKOFF,
        market="draw", model_prob=0.3, book_price=3.5, book_name="x", edge=0.01,
        kelly_stake=0.01, tier="free",
    )
    assert gold["color"] != free["color"]
    assert gold["color"] == 0xF1C40F


HANDICAP = {0.5: {"home": 0.62, "away": 0.38}, 1.5: {"home": 0.45, "away": 0.55}, 2.5: {"home": 0.28, "away": 0.72}}


def test_format_match_embed_reports_every_market_and_which_models_contributed():
    prediction = LivePrediction(
        home_team="Arsenal", away_team="Chelsea", home_win=0.5, draw=0.25, away_win=0.25,
        models_combined=("poisson_elo_form", "logreg"),
        over_under={1.5: {"over": 0.8, "under": 0.2}, 2.5: {"over": 0.55, "under": 0.45},
                    3.5: {"over": 0.3, "under": 0.7}},
        btts_yes=0.52, top_scorelines=[((1, 1), 0.12), ((2, 1), 0.1), ((1, 0), 0.09)],
        handicap=HANDICAP,
    )
    embed = format_match_embed(
        competition_name="Premier League", home_team="Arsenal", away_team="Chelsea",
        kickoff_utc=KICKOFF, prediction=prediction,
    )
    assert embed["footer"]["text"] == DISCLAIMER
    result_field = embed["fields"][0]["value"]
    assert "50.0%" in result_field
    assert "poisson_elo_form" in result_field and "logreg" in result_field
    goals_field = embed["fields"][1]["value"]
    assert "55%" in goals_field  # over 2.5
    scores_field = embed["fields"][2]["value"]
    assert "1-1" in scores_field
    handicap_field = embed["fields"][3]["value"]
    assert "Arsenal -0.5" in handicap_field and "62%" in handicap_field
    assert len(embed["fields"]) == 4  # no corners field when corners_over_under is None


def test_format_match_embed_shows_corners_field_only_when_model_has_real_corner_data():
    prediction = LivePrediction(
        home_team="Arsenal", away_team="Chelsea", home_win=0.5, draw=0.25, away_win=0.25,
        models_combined=("poisson_elo_form",),
        over_under={1.5: {"over": 0.8, "under": 0.2}, 2.5: {"over": 0.55, "under": 0.45},
                    3.5: {"over": 0.3, "under": 0.7}},
        btts_yes=0.52, top_scorelines=[((1, 1), 0.12), ((2, 1), 0.1), ((1, 0), 0.09)],
        handicap=HANDICAP,
        corners_over_under={8.5: {"over": 0.7, "under": 0.3}, 9.5: {"over": 0.55, "under": 0.45}},
    )
    embed = format_match_embed(
        competition_name="Premier League", home_team="Arsenal", away_team="Chelsea",
        kickoff_utc=KICKOFF, prediction=prediction,
    )
    corners_fields = [f for f in embed["fields"] if "Corners" in f["name"]]
    assert len(corners_fields) == 1
    assert "70%" in corners_fields[0]["value"]  # over 8.5
    assert not [f for f in embed["fields"] if "Cards" in f["name"]]  # no cards field when None


def test_format_match_embed_shows_cards_field_only_when_model_has_real_card_data():
    prediction = LivePrediction(
        home_team="Arsenal", away_team="Chelsea", home_win=0.5, draw=0.25, away_win=0.25,
        models_combined=("poisson_elo_form",),
        over_under={1.5: {"over": 0.8, "under": 0.2}, 2.5: {"over": 0.55, "under": 0.45},
                    3.5: {"over": 0.3, "under": 0.7}},
        btts_yes=0.52, top_scorelines=[((1, 1), 0.12), ((2, 1), 0.1), ((1, 0), 0.09)],
        handicap=HANDICAP,
        cards_over_under={3.5: {"over": 0.6, "under": 0.4}, 4.5: {"over": 0.4, "under": 0.6}},
    )
    embed = format_match_embed(
        competition_name="Premier League", home_team="Arsenal", away_team="Chelsea",
        kickoff_utc=KICKOFF, prediction=prediction,
    )
    cards_fields = [f for f in embed["fields"] if "Cards" in f["name"]]
    assert len(cards_fields) == 1
    assert "60%" in cards_fields[0]["value"]  # over 3.5
    assert not [f for f in embed["fields"] if "Corners" in f["name"]]  # no corners field when None


def test_combine_betslip_multiplies_independent_leg_probabilities():
    legs = [BetslipLeg("Arsenal to win", 0.5), BetslipLeg("Over 2.5 goals", 0.6)]
    combined_prob, combined_odds = combine_betslip(legs)
    assert combined_prob == pytest.approx(0.3)
    assert combined_odds == pytest.approx(1 / 0.3)


def test_combine_betslip_rejects_an_empty_slip():
    with pytest.raises(ValueError):
        combine_betslip([])


def test_format_betslip_embed_shows_every_leg_and_the_honest_combined_number():
    legs = [BetslipLeg("Arsenal to win", 0.55), BetslipLeg("Both teams to score: Yes", 0.52)]
    embed = format_betslip_embed(legs)

    assert embed["footer"]["text"] == DISCLAIMER
    legs_field = embed["fields"][0]["value"]
    assert "Arsenal to win" in legs_field and "55.0%" in legs_field
    assert "Both teams to score: Yes" in legs_field and "52.0%" in legs_field

    combined_field = embed["fields"][1]["value"]
    combined_prob, combined_odds = combine_betslip(legs)
    assert f"{combined_prob*100:.2f}%" in combined_field
    assert f"{combined_odds:.2f}" in combined_field
    # combining always shrinks probability below any single leg -- the honesty note must appear
    assert "lower than any single leg" in combined_field


def test_format_betslip_embed_omits_the_honesty_note_for_a_single_leg():
    # one leg can't be "lower than itself" -- combined_prob == best_leg_prob exactly
    embed = format_betslip_embed([BetslipLeg("Arsenal to win", 0.55)])
    combined_field = embed["fields"][1]["value"]
    assert "lower than any single leg" not in combined_field


def test_format_record_embed_reports_no_picks_cleanly():
    embed = format_record_embed({"n": 0})
    assert "No settled picks" in embed["description"]
    assert embed["footer"]["text"] == DISCLAIMER


def test_format_record_embed_reports_hit_rate_and_profit():
    summary = {"n": 10, "wins": 6, "hit_rate": 0.6, "profit_units": 1.5, "mean_clv": 0.01, "clv_n": 8}
    embed = format_record_embed(summary)
    value = embed["fields"][0]["value"]
    assert "60.0%" in value
    assert "+1.50" in value
    assert "+1.00%" in value
    assert embed["footer"]["text"] == DISCLAIMER


def test_format_model_embed_reports_no_champion_and_champion_cases():
    summaries = [
        {"family": "poisson_elo_form", "status": "no champion yet"},
        {"family": "logreg", "version": "v1", "trained_at": KICKOFF, "metrics": {"competition_code": "PL"}},
    ]
    embed = format_model_embed(summaries)
    assert "no champion yet" in embed["description"]
    assert "logreg" in embed["description"] and "v1" in embed["description"]
    assert embed["footer"]["text"] == DISCLAIMER


def test_format_recap_embed_reports_week_and_all_time_profit():
    stats = RecapStats(n_settled=4, n_wins=3, week_profit_units=1.4, all_time_profit_units=5.6, hit_rate=0.75)
    embed = format_recap_embed(stats)
    value = embed["fields"][0]["value"]
    assert "75.0%" in value
    assert "+1.40" in value
    assert "+5.60" in value
    assert embed["color"] == 0x2ECC71
    assert embed["footer"]["text"] == DISCLAIMER


def test_format_recap_embed_colors_red_on_a_losing_week():
    stats = RecapStats(n_settled=1, n_wins=0, week_profit_units=-1.0, all_time_profit_units=-1.0, hit_rate=0.0)
    embed = format_recap_embed(stats)
    assert embed["color"] == 0xE74C3C


def test_format_recap_embed_shows_na_hit_rate_when_nothing_settled_in_the_window():
    stats = RecapStats(n_settled=0, n_wins=0, week_profit_units=0.0, all_time_profit_units=5.0, hit_rate=None)
    embed = format_recap_embed(stats)
    assert "n/a" in embed["fields"][0]["value"]
