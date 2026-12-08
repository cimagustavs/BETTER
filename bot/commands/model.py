"""`/model` -- which model is currently CHAMPION for each tracked football baseline family, in
each tracked competition, and since when. Reads the registry (`models/registry.py`) directly;
never a fresh fit, since the whole point is to report which model is actually serving picks right
now. Looped over every competition in `scheduler.picks.TRACKED_COMPETITION_CODES` (added
2026-12-08, per your "I want every big league to be posted" request) since each one now has its
own independent champion -- most will honestly read "no champion yet" until that competition's
own retrain has produced and won one, same fail-safe behavior the rest of the pipeline relies on.
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.orm import Session

from bot.formatting import format_model_embed
from db.session import get_session
from models import registry
from scheduler.picks import TRACKED_COMPETITION_CODES

TRACKED_FAMILIES = ("poisson_elo_form", "logreg")


def model_summary(db: Session, sport: str = "football") -> list[dict]:
    summaries = []
    for competition_code in TRACKED_COMPETITION_CODES:
        for family in TRACKED_FAMILIES:
            champion = registry.get_champion(db, sport, family, competition_code)
            if champion is None:
                summaries.append({
                    "competition_code": competition_code, "family": family, "status": "no champion yet",
                })
                continue
            summaries.append({
                "competition_code": competition_code, "family": family,
                "version": champion.version, "trained_at": champion.trained_at,
                "metrics": champion.metrics or {},
            })
    return summaries


class ModelCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="model", description="Show the currently live model for each baseline family")
    async def model(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            summaries = model_summary(db)
        finally:
            db.close()
        await interaction.response.send_message(embed=discord.Embed.from_dict(format_model_embed(summaries)))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(ModelCog(bot))
