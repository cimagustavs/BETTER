"""`/betslip` -- PLAN.md's "Predicted betslip": a combined multi-leg selection built from the
model's genuinely calibrated per-market probabilities, never a hand-picked "most likely" parlay
with no real combined-odds check behind it.

Legs are the most recent generated `Pick`, one per DISTINCT fixture: `bot.formatting.combine_betslip`'s
own docstring is explicit that two legs from the SAME match would violate the independence
assumption its math relies on, so this command enforces that by construction rather than leaving
it to the caller. `format_betslip_embed` (already built and tested in `bot/formatting.py`) then
shows each leg's own probability plus the honest combined number -- lower than any single leg,
and said so in the embed, per PLAN.md's "honestly, even when that makes the slip look worse"
requirement.
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.orm import Session

from bot.formatting import BetslipLeg, format_betslip_embed, market_label
from db.models import Fixture, Pick
from db.session import get_session

DEFAULT_LEGS = 3


def candidate_legs(db: Session, sport: str = "football", limit: int = DEFAULT_LEGS) -> list[BetslipLeg]:
    """Up to `limit` legs, most-recently-generated first, one per distinct fixture. Joined the
    same way `bot/client.py` and `scheduler/settlement.py` join Pick to Fixture."""
    rows = (
        db.query(Pick, Fixture)
        .join(Fixture, Fixture.source_event_id == Pick.event_id)
        .filter(Pick.sport == sport)
        .order_by(Pick.posted_at.desc())
        .all()
    )
    legs: list[BetslipLeg] = []
    seen_fixtures: set[int] = set()
    for pick, fixture in rows:
        if fixture.id in seen_fixtures:
            continue
        seen_fixtures.add(fixture.id)
        legs.append(BetslipLeg(
            description=market_label(pick.market, fixture.home_name, fixture.away_name),
            model_prob=pick.model_prob,
        ))
        if len(legs) >= limit:
            break
    return legs


class BetslipCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="betslip", description="Show a predicted multi-leg betslip built from recent picks")
    async def betslip(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            legs = candidate_legs(db)
        finally:
            db.close()

        if not legs:
            await interaction.response.send_message("No picks available to build a betslip from yet.")
            return

        await interaction.response.send_message(embed=discord.Embed.from_dict(format_betslip_embed(legs)))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BetslipCog(bot))
