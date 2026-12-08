"""Corners-count baseline -- added 2026-12-08, originally per your "model only, no real price"
answer for corners (**correction, same day**: that answer was based on a check of
the-odds-api.com's own docs that actually failed with a DNS error before the host was added to
this session's network allowlist, and got misread as "no corners market" instead of "couldn't
check" -- a fresh fetch, now that the host resolves, shows The Odds API lists
`alternate_totals_corners` under "Other soccer betting markets." `ingestion/odds_api.py`'s new
`OddsApiEventMarketsSource` fetches it for real pricing now -- see PLAN.md). An independent-
Poisson model over each side's own corner count, same shape as `football_poisson_elo.py`'s goals
grid (`poisson_pmf`, reused directly from there) but deliberately simpler: no Dixon-Coles
low-score correction (that correction exists specifically for football's goal distribution being
lumpy at 0/1 -- there's no literature basis for assuming the same lumpiness in corner counts,
which run far higher) and no Elo/form blending (no established "corners Elo" concept anywhere
else in this project).

**No real backtest is possible yet, and that's by construction, not an oversight.**
`Result.home_corners`/`away_corners` are nullable columns added alongside this module
specifically to hold real per-match corner counts fetched by `ingestion/api_football.py`'s
fixture-statistics call -- but every match already in the database was ingested before that call
existed, so has NULL corners, and NOTHING backfills that retroactively (same reason
`odds_history`'s CLV is only ever populated going forward -- see PLAN.md). `build_corner_stats`
filters those matches out, so it returns None until enough NEW matches, ingested after this
shipped, have real counts. Once that happens, this should go through the same honest
walk-forward backtest (`backtest/walkforward.py`) every other baseline did before being trusted
for real money -- never assumed to work just because the math mirrors a model that did. Until
then, `models/live.py` surfaces this as an optional, frequently-None field; `scheduler/picks.py`
only turns it into a real Pick once a real price AND the min-edge threshold both clear, same as
every other market -- never a fabricated price.
"""
from __future__ import annotations

from features import football as football_features
from features.pointintime import MatchRecord
from models.baselines.football_poisson_elo import poisson_pmf

MAX_CORNERS = 20            # a Poisson tail cutoff, not an observed maximum -- plenty of headroom
CORNER_LINES = (8.5, 9.5, 10.5, 11.5)  # typical total-corners betting lines, for display only


def build_corner_stats(matches: list[MatchRecord]) -> dict | None:
    """Same recency-weighted, shrinkage-regularized attack/defense shape as
    `features.football.build_team_stats`, but over corner counts and only for matches that HAVE
    real corner counts (see module docstring for why that's likely empty for a while). None when
    no scored match has real corners yet."""
    scored = [m for m in matches if m.home_corners is not None and m.away_corners is not None]
    if not scored:
        return None

    home_games: dict[str, list[tuple]] = {}
    away_games: dict[str, list[tuple]] = {}
    total_home = total_away = 0
    for m in scored:
        home_games.setdefault(m.home, []).append((m.date, m.home_corners, m.away_corners))
        away_games.setdefault(m.away, []).append((m.date, m.away_corners, m.home_corners))
        total_home += m.home_corners
        total_away += m.away_corners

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
        "league_avg_home_corners": league_avg_home,
        "league_avg_away_corners": league_avg_away,
    }


def match_corners(stats: dict, home_team: str, away_team: str, min_games: int = 6) -> dict | None:
    """Total-corners over/under for one match -- None if either team isn't in `stats` or doesn't
    have `min_games` scored (real-corners) matches yet, same leakage/trust discipline every other
    market in this project uses."""
    teams = stats["teams"]
    if home_team not in teams or away_team not in teams:
        return None
    home, away = teams[home_team], teams[away_team]
    if home["games"] < min_games or away["games"] < min_games:
        return None

    exp_home = stats["league_avg_home_corners"] * home["home_attack"] * away["away_defense"]
    exp_away = stats["league_avg_away_corners"] * away["away_attack"] * home["home_defense"]

    grid = {}
    for hc in range(MAX_CORNERS + 1):
        for ac in range(MAX_CORNERS + 1):
            grid[(hc, ac)] = poisson_pmf(hc, exp_home) * poisson_pmf(ac, exp_away)
    gsum = sum(grid.values())
    if gsum == 0:
        return None
    grid = {k: v / gsum for k, v in grid.items()}

    over_under = {}
    for line in CORNER_LINES:
        thresh = int(line)
        p_under = sum(p for (hc, ac), p in grid.items() if hc + ac <= thresh)
        over_under[line] = {"over": 1 - p_under, "under": p_under}

    return {
        "exp_home_corners": exp_home,
        "exp_away_corners": exp_away,
        "over_under": over_under,
    }
