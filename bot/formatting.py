"""Phase 5's "Discord embed" box: turns a `Pick` row, a `models.live.LivePrediction`, or a list
of betslip legs into a Discord embed dict (`discord.py`'s `Embed.to_dict()` shape) -- the
successor to `soccer_model.py`'s `format_match_embed`, restyled for the new pipeline: every
number shown here is the model's own genuinely calibrated probability and a real bookmaker price
(`models/ev.py`, `models/kelly.py`, `models/live.py`), never the old bot's hand-set constants.

Every embed this module builds carries `DISCLAIMER` -- PLAN.md flags that the old bot had none
anywhere, and the new one wants it "on every message" (#picks, /match, the betslip alike).

This module is DB-free on purpose: it only ever formats values its caller already resolved
(a `Pick` row's own fields, a `LivePrediction`, a list of `BetslipLeg`s) -- no Session, no query --
so it stays trivially unit-testable and has no opinion on where its inputs came from.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

DISCLAIMER = (
    "⚠️ For informational purposes only, not financial advice. These are model "
    "probabilities, not certainties. Never stake more than you can afford to lose. 18+. If "
    "gambling is affecting you negatively: ncpgambling.org/chat or call 1-800-522-4700 (US), "
    "or begambleaware.org."
)

TIER_COLOR = {"free": 0x95A5A6, "silver": 0xBDC3C7, "gold": 0xF1C40F}
TIER_LABEL = {"free": "\U0001f193 Free", "silver": "\U0001f948 Silver", "gold": "\U0001f947 Gold"}


def _discord_timestamp(kickoff_utc: datetime) -> str:
    """Discord auto-localizes <t:unix:F> (full date/time) and <t:unix:R> (relative, "in 2 hours")
    to each viewer's own timezone -- same device old soccer_model.py used."""
    ts = int(kickoff_utc.timestamp())
    return f"<t:{ts}:F>  (<t:{ts}:R>)"


def market_label(market: str, home_team: str, away_team: str) -> str:
    """Public: `bot/commands/betslip.py` reuses this to describe a `Pick.market` as a leg
    without duplicating the mapping. Over/under lines (added 2026-12-08, alongside real pricing
    for them -- see `scheduler/picks.py`) fall through to the generic `Over 2.5`/`Under 2.5`
    formatting rather than the dict, since there's one line per goal threshold, not a fixed set.
    Handicap lines (added the same day, per your "go further with all the bets it analyses"
    request) format as the team's own name plus its signed line, e.g. "Arsenal -0.5" -- the
    standard Asian-handicap display convention, same signed format `ingestion/odds_api.py` stores
    and `ingestion/event_linking.outcome_name` resolves. Corners/cards lines (same day) fall
    through to `_over_under_label`, the same per-line reasoning as goals' over/under."""
    labels = {
        "home_win": f"{home_team} to win", "draw": "Draw", "away_win": f"{away_team} to win",
        "btts_yes": "Both teams to score: Yes", "btts_no": "Both teams to score: No",
    }
    if market in labels:
        return labels[market]
    if market.startswith("over_") or market.startswith("under_"):
        side, _, line = market.partition("_")
        return f"{side.capitalize()} {line} goals"
    if market.startswith("home_handicap_") or market.startswith("away_handicap_"):
        is_home = market.startswith("home_handicap_")
        prefix_len = len("home_handicap_") if is_home else len("away_handicap_")
        try:
            line = float(market[prefix_len:])
        except ValueError:
            return market
        team = home_team if is_home else away_team
        return f"{team} {line:+g}"
    if market.startswith("corners_over_") or market.startswith("corners_under_"):
        return _over_under_label(market, "corners_over_", "corners_under_", "corners")
    if market.startswith("cards_over_") or market.startswith("cards_under_"):
        return _over_under_label(market, "cards_over_", "cards_under_", "cards")
    return market


def _over_under_label(market: str, over_prefix: str, under_prefix: str, noun: str) -> str:
    """Shared by corners/cards (added 2026-12-08) -- same "Over 9.5 <noun>" shape, just a
    market-specific prefix instead of the generic goals "over_"/"under_" above."""
    is_over = market.startswith(over_prefix)
    line = market[len(over_prefix):] if is_over else market[len(under_prefix):]
    return f"{'Over' if is_over else 'Under'} {line} {noun}"


def format_pick_embed(
    *, competition_name: str, home_team: str, away_team: str, kickoff_utc: datetime,
    market: str, model_prob: float, book_price: float, book_name: str, edge: float,
    kelly_stake: float, tier: str,
) -> dict:
    """The #picks auto-post: the specific outcome, the model's real probability and edge against
    the book's own price, the Kelly-sized stake (a FRACTION of bankroll, not currency -- see
    `models.kelly.stake_fraction`'s own docstring), and the confidence tier -- plus the
    disclaimer, on every message, per PLAN.md's Phase 5 requirement."""
    label = market_label(market, home_team, away_team)
    fair_odds = 1.0 / model_prob if model_prob > 0 else float("inf")

    return {
        "title": f"{TIER_LABEL.get(tier, tier)} Pick: {home_team} vs {away_team}",
        "description": f"\U0001f550 Kickoff: {_discord_timestamp(kickoff_utc)}",
        "color": TIER_COLOR.get(tier, 0x95A5A6),
        "author": {"name": competition_name},
        "fields": [
            {
                "name": "\U0001f4c8 The Pick", "inline": False,
                "value": (
                    f"➡️ **{label}**\n"
                    f"Model probability `{model_prob*100:.1f}%`  •  Fair odds `{fair_odds:.2f}`\n"
                    f"Best price found: `{book_price:.2f}` ({book_name})  •  Edge `{edge*100:+.1f}%`"
                ),
            },
            {
                "name": "\U0001f4b0 Suggested Stake", "inline": False,
                "value": f"`{kelly_stake*100:.2f}%` of bankroll (fractional Kelly, capped)",
            },
        ],
        "footer": {"text": DISCLAIMER},
    }


def format_match_embed(
    *, competition_name: str, home_team: str, away_team: str, kickoff_utc: datetime, prediction,
) -> dict:
    """The `/match` command: the full multi-market spread for one fixture from
    `models.live.LivePrediction` -- every real number the combined model produces, never
    collapsed to one headline pick. `models_combined` is shown plainly so it's never ambiguous
    whether a number came from one baseline or the blend of two."""
    hw, dr, aw = prediction.home_win, prediction.draw, prediction.away_win
    ou = prediction.over_under
    scores_field = "\n".join(f"`{hg}-{ag}`  {p*100:.1f}%" for (hg, ag), p in prediction.top_scorelines)
    goals_field = (
        f"Over 1.5  `{ou[1.5]['over']*100:.0f}%`\n"
        f"Over 2.5  `{ou[2.5]['over']*100:.0f}%`\n"
        f"Over 3.5  `{ou[3.5]['over']*100:.0f}%`\n"
        f"BTTS  `{prediction.btts_yes*100:.0f}% yes`"
    )
    result_field = (
        f"\U0001f3e0 **{home_team}**  `{hw*100:.1f}%`\n"
        f"\U0001f91d Draw  `{dr*100:.1f}%`\n"
        f"✈️ **{away_team}**  `{aw*100:.1f}%`\n"
        f"_from: {', '.join(prediction.models_combined)}_"
    )

    # Handicap (added 2026-12-08, per your "go further with all the bets it analyses" request):
    # always shown from the home team's giving-goals side, same convention as "Goals" always
    # showing "Over" -- the away side's probability is just 1 minus this, per line.
    handicap_field = "\n".join(
        f"{home_team} {-line:+g}  `{sides['home']*100:.0f}%`"
        for line, sides in sorted(prediction.handicap.items())
    )
    fields = [
        {"name": "\U0001f4ca Match Result", "value": result_field, "inline": True},
        {"name": "\U0001f945 Goals", "value": goals_field, "inline": True},
        {"name": "\U0001f3af Likely Scores", "value": scores_field, "inline": True},
        {"name": "⚖️ Handicap", "value": handicap_field, "inline": True},
    ]
    # Corners/cards (corners added 2026-12-08, now priced for real -- see
    # models/baselines/football_corners.py's own docstring for the same-day correction; cards
    # added the same day, same treatment from the start): both None whenever there isn't enough
    # REAL corner/card history yet, which is most of the time right now since both can only ever
    # populate going forward -- omitted entirely rather than shown as a placeholder/zero.
    cou = prediction.corners_over_under
    if cou:
        corners_field = "\n".join(f"Over {line:g}  `{sides['over']*100:.0f}%`" for line, sides in sorted(cou.items()))
        fields.append({"name": "\U0001f6a9 Corners", "value": corners_field, "inline": True})
    cardsou = prediction.cards_over_under
    if cardsou:
        cards_field = "\n".join(f"Over {line:g}  `{sides['over']*100:.0f}%`" for line, sides in sorted(cardsou.items()))
        fields.append({"name": "\U0001f7e8 Cards", "value": cards_field, "inline": True})

    return {
        "title": f"⚽ {home_team}  vs  {away_team}",
        "description": f"\U0001f550 Kickoff: {_discord_timestamp(kickoff_utc)}",
        "color": 0x3498DB,
        "author": {"name": competition_name},
        "fields": fields,
        "footer": {"text": DISCLAIMER},
    }


def format_record_embed(summary: dict, sport: str = "football") -> dict:
    """The `/record` command: the model's real settled track record -- hit rate, flat-stake
    profit in units, and mean CLV where it's been captured. `summary` is whatever
    `bot.commands.record.record_summary` computed; this function only ever formats it."""
    if summary["n"] == 0:
        return {
            "title": f"\U0001f4ca {sport.title()} Record",
            "description": "No settled picks yet -- nothing to report.",
            "color": 0x95A5A6,
            "footer": {"text": DISCLAIMER},
        }
    clv_line = (
        f"Mean CLV: `{summary['mean_clv']*100:+.2f}%` (on {summary['clv_n']} picks with a captured closing line)"
        if summary["mean_clv"] is not None else "Mean CLV: no closing lines captured yet"
    )
    return {
        "title": f"\U0001f4ca {sport.title()} Record",
        "color": 0x2ECC71 if summary["profit_units"] >= 0 else 0xE74C3C,
        "fields": [{
            "name": "Settled Picks", "inline": False,
            "value": (
                f"`{summary['n']}` settled  •  `{summary['wins']}` wins "
                f"(`{summary['hit_rate']*100:.1f}%` hit rate)\n"
                f"Profit: `{summary['profit_units']:+.2f}` units (flat stake)\n"
                f"{clv_line}"
            ),
        }],
        "footer": {"text": DISCLAIMER},
    }


def format_model_embed(summaries: list[dict], sport: str = "football") -> dict:
    """The `/model` command: which model is currently CHAMPION for each tracked baseline family in
    each tracked competition, and since when -- `summaries` is whatever
    `bot.commands.model.model_summary` computed. `competition_code` is optional on each summary so
    older callers/tests without it still render (falls back to no prefix)."""
    lines = []
    for s in summaries:
        prefix = f"{s['competition_code']} / " if s.get("competition_code") else ""
        if s.get("status") == "no champion yet":
            lines.append(f"**{prefix}{s['family']}** -- no champion yet")
            continue
        metrics = ", ".join(f"{k}={v}" for k, v in s["metrics"].items()) or "no recorded metrics"
        lines.append(
            f"**{prefix}{s['family']}** -- version `{s['version']}`, champion since "
            f"`{s['trained_at'].strftime('%Y-%m-%d')}` ({metrics})"
        )
    return {
        "title": f"\U0001f9e0 {sport.title()} Models",
        "color": 0x3498DB,
        "description": "\n".join(lines),
        "footer": {"text": DISCLAIMER},
    }


def format_recap_embed(stats, sport: str = "football", window_days: int = 7) -> dict:
    """The weekly recap message that accompanies `bot.recap.render_chart`'s PNG -- `stats` is
    whatever `bot.recap.build_recap` computed (default `window_days` matches
    `bot.recap.DEFAULT_WINDOW_DAYS`). Kept separate from the chart image itself so the two can be
    tested independently."""
    hit_rate_line = f"{stats.hit_rate*100:.1f}%" if stats.hit_rate is not None else "n/a"
    return {
        "title": f"\U0001f4c5 Weekly Recap — {sport.title()}",
        "color": 0x2ECC71 if stats.week_profit_units >= 0 else 0xE74C3C,
        "fields": [{
            "name": f"Past {window_days} Days", "inline": False,
            "value": (
                f"`{stats.n_settled}` settled  •  `{stats.n_wins}` wins (`{hit_rate_line}` hit rate)\n"
                f"Profit this week: `{stats.week_profit_units:+.2f}` units\n"
                f"All-time profit: `{stats.all_time_profit_units:+.2f}` units"
            ),
        }],
        "footer": {"text": DISCLAIMER},
    }


@dataclass(frozen=True)
class BetslipLeg:
    description: str  # e.g. "Arsenal to win", human-readable, for display only
    model_prob: float


def combine_betslip(legs: Sequence[BetslipLeg]) -> tuple[float, float]:
    """(combined_prob, combined_fair_odds) for every leg hitting together, assuming the legs are
    independent events -- the standard simplifying assumption any multi-leg parlay price uses,
    same as treating each market's own probability as the whole story (no cross-market
    correlation model exists in this codebase). It is the CALLER's job to never combine two legs
    from the same fixture (e.g. "home win" and "BTTS: yes" in the same match), since those are
    not independent and this function has no way to detect that.

    Multiplying probabilities below 1.0 together only ever shrinks the combined number -- so a
    multi-leg slip's combined probability is mechanically lower, and its combined fair odds
    mechanically longer, than any single leg's own numbers. That is reported here exactly as
    computed, even when it makes the slip look worse than its best leg alone -- PLAN.md's
    explicit "honestly, even when that makes the slip look worse than any single leg" requirement,
    replacing the old bot's hand-picked top-3-legs parlay that never checked this at all."""
    if not legs:
        raise ValueError("combine_betslip needs at least one leg")
    combined_prob = 1.0
    for leg in legs:
        combined_prob *= leg.model_prob
    combined_odds = (1.0 / combined_prob) if combined_prob > 0 else float("inf")
    return combined_prob, combined_odds


def format_betslip_embed(legs: Sequence[BetslipLeg]) -> dict:
    """The predicted betslip: each leg's own probability shown alongside the honest combined
    number -- never a slip that hides how much weaker the combination is than its strongest leg."""
    combined_prob, combined_odds = combine_betslip(legs)

    legs_field = "\n".join(
        f"{i+1}. **{leg.description}** -- `{leg.model_prob*100:.1f}%`"
        for i, leg in enumerate(legs)
    )
    best_leg_prob = max(leg.model_prob for leg in legs)
    honesty_note = (
        f"Combined probability is lower than any single leg's own `{best_leg_prob*100:.1f}%` -- "
        "that's what combining legs always does, not a modeling error."
        if combined_prob < best_leg_prob else ""
    )

    return {
        "title": f"\U0001f3ab Predicted Betslip ({len(legs)} legs)",
        "color": 0x9B59B6,
        "fields": [
            {"name": "Legs", "value": legs_field, "inline": False},
            {
                "name": "Combined", "inline": False,
                "value": (
                    f"Combined implied probability: `{combined_prob*100:.2f}%`\n"
                    f"Combined fair odds: `{combined_odds:.2f}`"
                    + (f"\n_{honesty_note}_" if honesty_note else "")
                ),
            },
        ],
        "footer": {"text": DISCLAIMER},
    }
