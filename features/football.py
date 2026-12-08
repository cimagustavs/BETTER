"""Point-in-time football features -- ported from the old soccer_model.py's build_team_stats /
compute_elo / _form_ppg, with the football-data.org JSON parsing stripped out: these functions
take `MatchRecord`s (features/pointintime.py), so they work the same whether the data came from
football-data.org, API-Football, or a future source.

No xG here -- dropped per PLAN.md's Open Questions. Lineup/injury flags (API-Football) aren't
wired into the feature vector yet; `TeamStats`/`Lineup` exist in the schema but this phase's
baselines (Poisson+Elo+form, logistic regression) don't need them to produce a first honest
backtest. Wiring them in is a natural Phase 3 addition once there's a deep model that can use a
richer feature set.
"""
from __future__ import annotations

import math

from features.pointintime import MatchRecord

RECENCY_DECAY = 0.93   # each game back in time counts ~7% less than the one after it
PRIOR_STRENGTH = 4.0   # pseudo-matches of league-average form mixed into every team's rate

ELO_START = 1500.0
ELO_K = 20.0
ELO_HOME_ADV = 60.0
ELO_DRAW_MAX = 0.28
ELO_DRAW_SCALE = 300.0

FORM_HOME_ADV_PPG = 0.35


def shrunk_weighted_rates(
    games: list[tuple], prior_for: float, prior_against: float,
) -> tuple[float, float]:
    """Recency-weighted for/against rate, shrunk toward a league prior with PRIOR_STRENGTH
    pseudo-matches. `games`: list of (date, for, against) -- goals here, but the math is equally
    valid for any count stat (`models/baselines/football_corners.py` reuses this directly rather
    than re-deriving the same recency-weighting, made public for exactly that reuse). Returns
    (rate_for, rate_against), both strictly positive so a small sample can never zero out an
    opponent's expected rate."""
    if not games:
        return prior_for, prior_against
    games_sorted = sorted(games, key=lambda g: g[0], reverse=True)
    weight_sum = gf_sum = ga_sum = 0.0
    for i, (_, gf, ga) in enumerate(games_sorted):
        w = RECENCY_DECAY**i
        weight_sum += w
        gf_sum += w * gf
        ga_sum += w * ga
    gf_rate = (gf_sum + PRIOR_STRENGTH * prior_for) / (weight_sum + PRIOR_STRENGTH)
    ga_rate = (ga_sum + PRIOR_STRENGTH * prior_against) / (weight_sum + PRIOR_STRENGTH)
    return gf_rate, ga_rate


def _form_ppg(games: list[tuple], max_games: int = 6) -> float:
    """Recency-weighted points per game over a team's most recent matches (win=3, draw=1, loss=0)."""
    games_sorted = sorted(games, key=lambda g: g[0], reverse=True)[:max_games]
    if not games_sorted:
        return 1.5  # neutral prior (~mid-table)
    wsum = psum = 0.0
    for i, (_, gf, ga) in enumerate(games_sorted):
        w = RECENCY_DECAY**i
        pts = 3 if gf > ga else (1 if gf == ga else 0)
        wsum += w
        psum += w * pts
    return psum / wsum


def compute_elo(matches: list[MatchRecord], neutral: bool) -> dict[str, float]:
    """Sequential Elo over the match history (already point-in-time by construction -- `matches`
    is whatever the caller loaded via features/pointintime.load_finished_matches), with a mild
    margin-of-victory multiplier."""
    ratings: dict[str, float] = {}
    home_adv = 0.0 if neutral else ELO_HOME_ADV
    for m in sorted(matches, key=lambda x: x.date):
        rh = ratings.get(m.home, ELO_START)
        ra = ratings.get(m.away, ELO_START)
        exp_h = 1.0 / (1.0 + 10 ** (-(rh - ra + home_adv) / 400.0))
        act_h = 1.0 if m.home_goals > m.away_goals else (0.5 if m.home_goals == m.away_goals else 0.0)
        mov = math.log(abs(m.home_goals - m.away_goals) + 1) + 1.0
        delta = ELO_K * mov * (act_h - exp_h)
        ratings[m.home] = rh + delta
        ratings[m.away] = ra - delta
    return ratings


def build_team_stats(matches: list[MatchRecord], pooled: bool = False) -> dict | None:
    """Compute recency-weighted, shrinkage-regularized attack/defense ratings per team, plus Elo
    and recent form, from a point-in-time match list.

    pooled=False (club leagues): split home and away form -- home advantage is real and samples
    are large (~19 home + 19 away over a season).
    pooled=True (national-team tournaments): combine home and away, since venues are effectively
    neutral and per-side samples are tiny (1-2 games).
    """
    home_matches: dict[str, list[tuple]] = {}
    away_matches: dict[str, list[tuple]] = {}

    total_home_goals = total_away_goals = total_games = 0
    n_home = n_draw = n_away = 0

    for m in matches:
        home_matches.setdefault(m.home, []).append((m.date, m.home_goals, m.away_goals))
        away_matches.setdefault(m.away, []).append((m.date, m.away_goals, m.home_goals))

        total_home_goals += m.home_goals
        total_away_goals += m.away_goals
        total_games += 1
        if m.home_goals > m.away_goals:
            n_home += 1
        elif m.home_goals == m.away_goals:
            n_draw += 1
        else:
            n_away += 1

    if total_games == 0:
        return None

    # A floor, not a realistic value: with a large enough sample this is never reached, but a
    # tiny early-history sample (the first handful of matches in a competition) could otherwise
    # have zero home (or away) goals and divide by zero below. The ratios that come out of such
    # a sample are already untrustworthy either way -- callers filter on `games` / `min_games`
    # before using them for anything -- this just keeps that filtering the thing that matters,
    # not a crash.
    league_avg_home_goals = max(total_home_goals / total_games, 1e-6)
    league_avg_away_goals = max(total_away_goals / total_games, 1e-6)
    league_avg_goals = max((total_home_goals + total_away_goals) / (2 * total_games), 1e-6)
    base_rate = (n_home / total_games, n_draw / total_games, n_away / total_games)

    teams = set(home_matches) | set(away_matches)
    stats = {}
    for team in teams:
        h_games = home_matches.get(team, [])
        a_games = away_matches.get(team, [])

        if pooled:
            all_games = h_games + a_games
            gf, ga = shrunk_weighted_rates(all_games, league_avg_goals, league_avg_goals)
            attack = gf / league_avg_goals
            defense = ga / league_avg_goals
            home_attack = away_attack = attack
            home_defense = away_defense = defense
        else:
            h_gf, h_ga = shrunk_weighted_rates(h_games, league_avg_home_goals, league_avg_away_goals)
            a_gf, a_ga = shrunk_weighted_rates(a_games, league_avg_away_goals, league_avg_home_goals)
            home_attack = h_gf / league_avg_home_goals
            home_defense = h_ga / league_avg_away_goals
            away_attack = a_gf / league_avg_away_goals
            away_defense = a_ga / league_avg_home_goals

        stats[team] = {
            "home_attack": home_attack,
            "home_defense": home_defense,
            "away_attack": away_attack,
            "away_defense": away_defense,
            "games": len(h_games) + len(a_games),
            "form_ppg": _form_ppg(h_games + a_games),
        }

    return {
        "teams": stats,
        "league_avg_home_goals": league_avg_home_goals,
        "league_avg_away_goals": league_avg_away_goals,
        "elo": compute_elo(matches, pooled),
        "neutral": pooled,
        "base_rate": base_rate,
    }


def elo_result(stats: dict, home_team: str, away_team: str) -> tuple[float, float, float]:
    """Elo-implied (home_win, draw, away_win) for one match."""
    elo = stats.get("elo", {})
    rh = elo.get(home_team, ELO_START)
    ra = elo.get(away_team, ELO_START)
    home_adv = 0.0 if stats.get("neutral") else ELO_HOME_ADV
    diff = rh - ra + home_adv
    we = 1.0 / (1.0 + 10 ** (-diff / 400.0))
    p_draw = ELO_DRAW_MAX * math.exp(-((diff / ELO_DRAW_SCALE) ** 2))
    p_home = max(we - p_draw / 2.0, 0.0)
    p_away = max((1.0 - we) - p_draw / 2.0, 0.0)
    s = p_home + p_draw + p_away
    return p_home / s, p_draw / s, p_away / s


def form_result(stats: dict, home_team: str, away_team: str) -> tuple[float, float, float]:
    """Recent-form-implied (home_win, draw, away_win) for one match."""
    teams = stats["teams"]
    hp = teams[home_team].get("form_ppg", 1.5)
    ap = teams[away_team].get("form_ppg", 1.5)
    if not stats.get("neutral"):
        hp += FORM_HOME_ADV_PPG
    we = hp / (hp + ap) if (hp + ap) > 0 else 0.5
    p_draw = 0.30 * math.exp(-(((we - 0.5) / 0.22) ** 2))
    p_home = max(we - p_draw / 2.0, 0.0)
    p_away = max((1.0 - we) - p_draw / 2.0, 0.0)
    s = p_home + p_draw + p_away
    return p_home / s, p_draw / s, p_away / s
