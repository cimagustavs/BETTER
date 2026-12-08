"""Phase 5's "Live prediction" box: the single multi-market prediction for an upcoming (not yet
played) fixture that the pick-generation job, `/match`, and the predicted betslip all read from --
so there is exactly one place that turns "the champion models, right now" into a number, instead
of each caller re-deriving it slightly differently.

Only 1X2 is ever combined across models: `football_poisson_elo.match_probabilities` is the only
baseline with over/under, BTTS, Asian handicap, and scorelines at all (`football_logreg` only ever
produced 1X2, see its own module docstring) -- so those extra markets are reported honestly as
"from the poisson_elo model alone," never silently presented as if two models agreed on them.
Corners and cards (`football_corners`/`football_cards`) are separate, standalone Poisson models,
not part of poisson_elo at all -- see their own module docstrings for why neither gets Elo/form
blending.

Both models are read as whatever is currently CHAMPION in the registry (models/registry.py), with
their FROZEN promoted parameters -- never a fresh fit here, for the same reason
scheduler/retrain.py's promotion gate never re-fits the champion to compare against it: a live
prediction must reflect the model that actually won promotion, not a new one nobody has graded.

Only football is supported right now. Every competition in `scheduler.picks.TRACKED_COMPETITION_CODES`
can have its own usable champion (added 2026-12-08, per your "I want every big league to be
posted" request) -- `registry.get_champion` is keyed on `(sport, family, competition_code)`, not
just `(sport, family)`, so a competition with no retrained champion of its own (not enough ingested
history yet) simply returns None here, same as `min_games` failing for a thin team: never a
cross-competition champion applied to the wrong league's stats.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from db.models import Sport
from features import football as football_features
from features.pointintime import load_finished_matches
from models import registry
from models.baselines import football_cards, football_corners, football_logreg, football_poisson_elo
from models.combined import combine_1x2

SPORT = Sport.FOOTBALL.value
POISSON_FAMILY = "poisson_elo_form"
LOGREG_FAMILY = "logreg"


@dataclass(frozen=True)
class LivePrediction:
    home_team: str
    away_team: str
    home_win: float
    draw: float
    away_win: float
    models_combined: tuple[str, ...]  # which families' 1X2 went into home_win/draw/away_win
    over_under: dict[float, dict[str, float]]  # from poisson_elo alone -- see module docstring
    btts_yes: float                            # from poisson_elo alone
    top_scorelines: list[tuple[tuple[int, int], float]]  # from poisson_elo alone
    # Asian handicap, half-goal lines only (added 2026-12-08, per your "go further with all the
    # bets it analyses" request) -- from poisson_elo alone, same as over_under/btts_yes above.
    # {line: {"home": p, "away": p}}; see football_poisson_elo.HANDICAP_LINES for which lines and
    # why only half-goal ones. Never None: it's derived from the same scoreline grid as
    # over_under, which the poisson_elo champion always produces.
    handicap: dict[float, dict[str, float]]
    # Added 2026-12-08, now priced for real (ingestion/odds_api.py's OddsApiEventMarketsSource --
    # see models/baselines/football_corners.py's own docstring for the same-day correction): None
    # until enough matches with REAL corner counts have been ingested, which is most of the time
    # right now since this can only ever populate going forward.
    corners_over_under: dict[float, dict[str, float]] | None = None
    # Added 2026-12-08, same shape and same real-data gap as corners_over_under, for total cards
    # (models/baselines/football_cards.py) -- also priced for real from the start.
    cards_over_under: dict[float, dict[str, float]] | None = None


def predict_live_match(
    db: Session, competition_code: str, home_team: str, away_team: str,
    as_of: datetime | None = None, min_games: int = 6,
) -> LivePrediction | None:
    """None whenever a real prediction can't honestly be made yet: no promoted poisson_elo_form
    champion at all, or either team doesn't have `min_games` games of history as of `as_of` --
    the caller (the pick-generation job) must treat None as "skip this fixture for now," never as
    a market it fell back to guessing on. The logreg baseline is optional: its contribution to the
    combined 1X2 is skipped (not an error) whenever there's no logreg champion, no saved artifact,
    or its own `min_games` check doesn't clear -- the poisson_elo champion is the one model this
    function cannot do without."""
    as_of = as_of or datetime.now(timezone.utc)
    matches = load_finished_matches(db, competition_code, as_of=as_of)

    poisson_champion = registry.get_champion(db, SPORT, POISSON_FAMILY, competition_code)
    if poisson_champion is None:
        return None

    stats = football_features.build_team_stats(matches)
    if stats is None:
        return None

    alpha = (poisson_champion.metrics or {}).get("calibration_alpha", football_poisson_elo.DEFAULT_CALIBRATION_ALPHA)
    poisson_pred = football_poisson_elo.match_probabilities(
        stats, home_team, away_team, min_games=min_games, calibration_alpha=alpha,
    )
    if poisson_pred is None:
        return None

    predictions_1x2 = [(poisson_pred["home_win"], poisson_pred["draw"], poisson_pred["away_win"])]
    models_combined = [POISSON_FAMILY]

    logreg_champion = registry.get_champion(db, SPORT, LOGREG_FAMILY, competition_code)
    if logreg_champion is not None and logreg_champion.artifact_path:
        fitted = football_logreg.load(logreg_champion.artifact_path)
        if fitted is not None:
            logreg_probs = football_logreg.predict_match(
                matches, fitted, home_team, away_team, as_of, min_games=min_games,
            )
            if logreg_probs is not None:
                predictions_1x2.append((logreg_probs["H"], logreg_probs["D"], logreg_probs["A"]))
                models_combined.append(LOGREG_FAMILY)

    home_win, draw, away_win = combine_1x2(*predictions_1x2)

    corner_stats = football_corners.build_corner_stats(matches)
    corners_prediction = (
        football_corners.match_corners(corner_stats, home_team, away_team, min_games=min_games)
        if corner_stats is not None else None
    )

    card_stats = football_cards.build_card_stats(matches)
    cards_prediction = (
        football_cards.match_cards(card_stats, home_team, away_team, min_games=min_games)
        if card_stats is not None else None
    )

    return LivePrediction(
        home_team=home_team, away_team=away_team,
        home_win=home_win, draw=draw, away_win=away_win,
        models_combined=tuple(models_combined),
        over_under=poisson_pred["over_under"],
        btts_yes=poisson_pred["btts_yes"],
        top_scorelines=poisson_pred["top_scorelines"],
        handicap=poisson_pred["handicap"],
        cards_over_under=cards_prediction["over_under"] if cards_prediction else None,
        corners_over_under=corners_prediction["over_under"] if corners_prediction else None,
    )
