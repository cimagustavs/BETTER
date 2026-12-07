"""`/record` -- the model's real settled track record: hit rate, flat-stake profit in units, and
mean CLV where a closing line was actually captured. Every number here comes from `Settlement`
rows `scheduler/settlement.py` already wrote; this command does no grading of its own.
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.orm import Session

from bot.formatting import format_record_embed
from db.models import Pick, Settlement
from db.session import get_session


def record_summary(db: Session, sport: str = "football") -> dict:
    settlements = (
        db.query(Settlement)
        .join(Pick, Pick.id == Settlement.pick_id)
        .filter(Pick.sport == sport)
        .all()
    )
    n = len(settlements)
    if n == 0:
        return {"n": 0}

    wins = sum(1 for s in settlements if s.hit)
    profit_units = sum(s.profit_units for s in settlements)
    clv_values = [s.clv for s in settlements if s.clv is not None]
    mean_clv = sum(clv_values) / len(clv_values) if clv_values else None

    return {
        "n": n, "wins": wins, "hit_rate": wins / n, "profit_units": profit_units,
        "mean_clv": mean_clv, "clv_n": len(clv_values),
    }


class RecordCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="record", description="Show the model's real settled track record")
    async def record(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            summary = record_summary(db)
        finally:
            db.close()
        await interaction.response.send_message(embed=discord.Embed.from_dict(format_record_embed(summary)))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(RecordCog(bot))
