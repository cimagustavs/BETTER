"""`/picks` -- the N most recently generated Pick rows, each rendered exactly as #picks' own
auto-post does (`bot.formatting.format_pick_embed`), so the command and the channel never show
two different presentations of the same data.
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.orm import Session

from bot.formatting import format_pick_embed
from db.models import Fixture, Pick
from db.session import get_session

DEFAULT_LIMIT = 5
MAX_EMBEDS_PER_MESSAGE = 10  # a hard Discord limit, not a design choice


def recent_picks(db: Session, sport: str = "football", limit: int = DEFAULT_LIMIT) -> list[tuple[Pick, Fixture]]:
    return (
        db.query(Pick, Fixture)
        .join(Fixture, Fixture.source_event_id == Pick.event_id)
        .filter(Pick.sport == sport)
        .order_by(Pick.posted_at.desc())
        .limit(limit)
        .all()
    )


class PicksCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="picks", description="Show the most recently generated picks")
    async def picks(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            rows = recent_picks(db)
        finally:
            db.close()

        if not rows:
            await interaction.response.send_message("No picks generated yet.")
            return

        embeds = [
            discord.Embed.from_dict(format_pick_embed(
                competition_name=fixture.competition_name, home_team=fixture.home_name,
                away_team=fixture.away_name, kickoff_utc=fixture.kickoff_utc, market=pick.market,
                model_prob=pick.model_prob, book_price=pick.book_price, book_name=pick.book_name,
                edge=pick.edge, kelly_stake=pick.kelly_stake, tier=pick.tier,
            ))
            for pick, fixture in rows[:MAX_EMBEDS_PER_MESSAGE]
        ]
        await interaction.response.send_message(embeds=embeds)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PicksCog(bot))
