"""`/admin ...` -- force retrain, pause/resume picks, change an admin-tunable threshold, and a
scraper health check. Every subcommand requires Discord's own Administrator permission
(`app_commands.default_permissions`); Discord enforces that before the interaction ever reaches
this code, so there's no separate allow-list to keep in sync here.
"""
from __future__ import annotations

import os
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import func
from sqlalchemy.orm import Session

from bot.tickets import is_ticket_channel
from config import set_value
from db.models import RawSnapshot
from db.session import get_session
from monitoring.drift import PAUSE_CONFIG_KEY, is_paused
from scheduler.retrain import retrain_football


def scraper_health(db: Session) -> dict[str, datetime]:
    """Most recent `fetched_at` per ingestion source, from `raw_snapshots` -- a quick staleness
    check without re-running any scraper."""
    rows = db.query(RawSnapshot.source, func.max(RawSnapshot.fetched_at)).group_by(RawSnapshot.source).all()
    return dict(rows)


@app_commands.default_permissions(administrator=True)
class AdminCog(commands.GroupCog, name="admin"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="retrain", description="Force an immediate retrain + promotion-gate run")
    async def retrain(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer(thinking=True)
        db = get_session()
        try:
            runs = retrain_football(db)
        finally:
            db.close()
        lines = [f"- `{r.result}`" for r in runs]
        await interaction.followup.send("Retrain complete:\n" + "\n".join(lines))

    @app_commands.command(name="pause", description="Pause picks generation (same flag the drift monitor can set)")
    async def pause(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            set_value(db, PAUSE_CONFIG_KEY, "True", updated_by=str(interaction.user))
            db.commit()
        finally:
            db.close()
        await interaction.response.send_message("Picks generation paused.")

    @app_commands.command(name="resume", description="Resume picks generation")
    async def resume(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            set_value(db, PAUSE_CONFIG_KEY, "False", updated_by=str(interaction.user))
            db.commit()
        finally:
            db.close()
        await interaction.response.send_message("Picks generation resumed.")

    @app_commands.command(name="set_threshold", description="Set an admin-tunable Config value")
    @app_commands.describe(key="Config key, e.g. min_edge, kelly_fraction, gold_confidence_threshold", value="New value")
    async def set_threshold(self, interaction: discord.Interaction, key: str, value: str) -> None:
        db = get_session()
        try:
            set_value(db, key, value, updated_by=str(interaction.user))
            db.commit()
        finally:
            db.close()
        await interaction.response.send_message(f"`{key}` set to `{value}`.")

    @app_commands.command(name="health", description="Show scraper freshness and the picks-paused flag")
    async def health(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            health_report = scraper_health(db)
            paused = is_paused(db)
        finally:
            db.close()

        if health_report:
            lines = [f"- `{source}`: last fetched `{fetched_at.isoformat()}`" for source, fetched_at in health_report.items()]
        else:
            lines = ["- no raw snapshots recorded yet"]
        await interaction.response.send_message(
            f"Picks paused: `{paused}`\n\nScraper freshness:\n" + "\n".join(lines)
        )

    @app_commands.command(
        name="grant_vip", description="Grant Gold VIP after confirming payment yourself, and close the ticket"
    )
    @app_commands.describe(user="The customer to grant Gold VIP to")
    async def grant_vip(self, interaction: discord.Interaction, user: discord.Member) -> None:
        role_id = os.environ.get("GOLD_VIP_ROLE_ID")
        role = interaction.guild.get_role(int(role_id)) if (interaction.guild and role_id) else None
        if role is None:
            await interaction.response.send_message(
                "Gold VIP role not found -- check `GOLD_VIP_ROLE_ID`.", ephemeral=True
            )
            return

        await user.add_roles(role, reason=f"Gold VIP payment confirmed by {interaction.user}")
        await interaction.response.send_message(f"Granted {role.mention} to {user.mention}.")

        channel = interaction.channel
        if isinstance(channel, discord.TextChannel) and is_ticket_channel(channel.name):
            await channel.send("Payment confirmed, role granted -- closing this ticket.")
            await channel.delete(reason=f"Gold VIP ticket closed by {interaction.user}")

    @app_commands.command(name="close_ticket", description="Close the current ticket channel without granting a role")
    async def close_ticket(self, interaction: discord.Interaction) -> None:
        channel = interaction.channel
        if not (isinstance(channel, discord.TextChannel) and is_ticket_channel(channel.name)):
            await interaction.response.send_message("Run this inside a ticket channel.", ephemeral=True)
            return
        await interaction.response.send_message("Closing ticket.")
        await channel.delete(reason=f"Ticket closed by {interaction.user}")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(AdminCog(bot))
