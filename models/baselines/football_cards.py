"""Total-cards baseline -- added 2026-12-08, same tick as the correction in
`football_corners.py` (it wrongly said The Odds API has no corners market; a fresh fetch, now
that the-odds-api.com's docs host is allowlisted for this session, shows it lists
`alternate_totals_corners` AND `alternate_totals_cards` under "Other soccer betting markets" --
see PLAN.md). Built alongside real pricing from the start, unlike corners' original model-only
launch: `ingestion/odds_api.py`'s new `OddsApiEventMarketsSource` fetches both.

Identical independent-Poisson shape to `football_corners.py` -- same `poisson_pmf` reuse, same
no-Dixon-Coles / no-Elo reasoning (no literature basis for either over card counts, and no
established "cards Elo" concept anywhere in this project). `CARD_LINES` are typical total-cards
betting lines, not derived from anything.

**Same real-data gap as corners, for the same reason.** `Result.home_cards`/`away_cards` are
nullable columns `ingestion/api_football.py`'s `_store_cards` populates going FORWARD only --
every match already in the database has NULL cards and nothing backfills that. `build_card_stats`
filters those out, so it returns None until enough new matches have real counts. Needs the same
honest walk-forward backtest (`backtest/walkforward.py`) before being trusted for real money --
never assumed to work just because the math mirrors corners', which hasn't been backtested either.
Until then, `models/live.py` surfaces this as an optional, frequently-None field, and
`scheduler/picks.py` only ever creates a cards Pick when both a real model number AND a real
price exist -- same discipline as every other market.
"""
from __future__ import annotations

from features import football as football_features
from features.pointintime import MatchRecord
from models.baselines.football_poisson_elo import poisson_pmf

MAX_CARDS = 15                        # a Poisson tail cutoff, not an observed maximum
CARD_LINES = (2.5, 3.5, 4.5, 5.5)      # typical total-cards betting lines, for display/pricing


def build_card_stats(matches: list[MatchRecord]) -> dict | None:
    """Same recency-weighted, shrinkage-regularized attack/defense shape as
    `football_corners.build_corner_stats`, but over total card counts (yellow + red) and only for
    matches that HAVE real card counts (see module docstring for why that's likely empty for a
    while). None when no scored match has real cards yet."""
    scored = [m for m in matches if m.home_cards is not None and m.away_cards is not None]
    if not scored:
        return None

    home_games: dict[str, list[tuple]] = {}
    away_games: dict[str, list[tuple]] = {}
    total_home = total_away = 0
    for m in scored:
        home_games.setdefault(m.home, []).append((m.date, m.home_cards, m.away_cards))
        away_games.setdefault(m.away, []).append((m.date, m.away_cards, m.home_cards))
        total_home += m.home_cards
        total_away += m.away_cards

    n = len(scored)
    league_avg_home = max(total_home / n, 1e-6)
    league_avg_away = max(total_away / n, 1e-6)

    teams = set(home_games) | set(away_games)
    stats = {}
    for team in teams:
        h_games = home_games.get(team, [])
        a_games = away_games.get(team, [])
        h_for, h_against = football_features.shrunk_weighted_rates(h_games, league_avg_home, league_avg_away)
        a_for, a_against = football_features.shrunk_weighted_rates(a_games, league_avg_away, league_avg_home)
        stats[team] = {
            "home_attack": h_for / league_avg_home,
            "home_defense": h_against / league_avg_away,
            "away_attack": a_for / league_avg_away,
            "away_defense": a_against / league_avg_home,
            "games": len(h_games) + len(a_games),
        }

    return {
        "teams": stats,
        "league_avg_home_cards": league_avg_home,
        "league_avg_away_cards": league_avg_away,
    }


def match_cards(stats: dict, home_team: str, away_team: str, min_games: int = 6) -> dict | None:
    """Total-cards over/under for one match -- None if either team isn't in `stats` or doesn't
    have `min_games` scored (real-cards) matches yet, same leakage/trust discipline every other
    market in this project uses."""
    teams = stats["teams"]
    if home_team not in teams or away_team not in teams:
        return None
    home, away = teams[home_team], teams[away_team]
    if home["games"] < min_games or away["games"] < min_games:
        return None

    exp_home = stats["league_avg_home_cards"] * home["home_attack"] * away["away_defense"]
    exp_away = stats["league_avg_away_cards"] * away["away_attack"] * home["home_defense"]

    grid = {}
    for hc in range(MAX_CARDS + 1):
        for ac in range(MAX_CARDS + 1):
            grid[(hc, ac)] = poisson_pmf(hc, exp_home) * poisson_pmf(ac, exp_away)
    gsum = sum(grid.values())
    if gsum == 0:
        return None
    grid = {k: v / gsum for k, v in grid.items()}

    over_under = {}
    for line in CARD_LINES:
        thresh = int(line)
        p_under = sum(p for (hc, ac), p in grid.items() if hc + ac <= thresh)
        over_under[line] = {"over": 1 - p_under, "under": p_under}

    return {
        "exp_home_cards": exp_home,
        "exp_away_cards": exp_away,
        "over_under": over_under,
    }
