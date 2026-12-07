"""`/health` -- a lightweight, non-admin liveness check: is the bot connected, can it reach the
database, and is picks generation currently paused. Distinct from `/admin health`
(bot/commands/admin.py), which requires Administrator and reports ingestion-scraper staleness --
this one is cheap enough for anyone to run to check "is everything basically working."
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import text
from sqlalchemy.orm import Session

from db.session import get_session
from monitoring.drift import is_paused


def check_db(db: Session) -> bool:
    try:
        db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


class HealthCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="health", description="Quick liveness check: bot, database, picks status")
    async def health(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            db_ok = check_db(db)
            paused = is_paused(db) if db_ok else None
        finally:
            db.close()

        db_line = "\U0001f7e2 reachable" if db_ok else "\U0001f534 unreachable"
        lines = [
            f"Bot: \U0001f7e2 online (latency `{self.bot.latency*1000:.0f}ms`)",
            f"Database: {db_line}",
        ]
        if db_ok:
            status_line = "⏸️ paused" if paused else "▶️ running"
            lines.append(f"Picks generation: {status_line}")
        await interaction.response.send_message("\n".join(lines))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(HealthCog(bot))
