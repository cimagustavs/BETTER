"""`/buy_vip` -- opens a private ticket channel for a Gold VIP purchase: posts the price and the
Solana wallet to send payment to, then waits for an admin to confirm the transfer and run
`/admin grant_vip` (bot/commands/admin.py), which grants the role and closes the ticket.

This bot never touches a blockchain or verifies payment itself -- see bot/tickets.py's docstring.
"""
from __future__ import annotations

import os

import discord
from discord import app_commands
from discord.ext import commands

from bot.tickets import PLAN_LABEL, is_ticket_channel, price_usd, ticket_channel_name

GOLD_COLOR = 0xF1C40F


class TicketsCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="buy_vip", description="Open a ticket to purchase Gold VIP")
    @app_commands.describe(plan="Billing period")
    @app_commands.choices(plan=[
        app_commands.Choice(name="Monthly -- $30", value="monthly"),
        app_commands.Choice(name="Yearly -- $250", value="yearly"),
    ])
    async def buy_vip(self, interaction: discord.Interaction, plan: app_commands.Choice[str]) -> None:
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message("Run this in the server, not a DM.", ephemeral=True)
            return

        wallet = os.environ.get("SOL_WALLET_ADDRESS")
        if not wallet:
            await interaction.response.send_message(
                "VIP purchases aren't set up yet -- ping an admin.", ephemeral=True
            )
            return

        name = ticket_channel_name(interaction.user.id)
        existing = discord.utils.get(guild.text_channels, name=name)
        if existing is not None:
            await interaction.response.send_message(
                f"You already have an open ticket: {existing.mention}", ephemeral=True
            )
            return

        category_id = os.environ.get("TICKET_CATEGORY_ID")
        category = guild.get_channel(int(category_id)) if category_id else None
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            interaction.user: discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            ),
        }
        channel = await guild.create_text_channel(
            name,
            category=category if isinstance(category, discord.CategoryChannel) else None,
            overwrites=overwrites,
            topic=f"Gold VIP ticket | buyer_id={interaction.user.id} | plan={plan.value}",
            reason=f"Gold VIP ticket opened by {interaction.user}",
        )

        embed = discord.Embed(
            title=f"\U0001f947 Gold VIP -- {plan.name}",
            description=(
                "Send the payment in **SOL** to the wallet below, then wait here -- an admin "
                "verifies the transfer and grants your role within **24 hours**."
            ),
            color=GOLD_COLOR,
        )
        embed.add_field(name="Price", value=f"${price_usd(plan.value)} ({PLAN_LABEL[plan.value]})", inline=True)
        embed.add_field(name="Solana wallet", value=f"`{wallet}`", inline=False)
        embed.set_footer(text="Only send SOL to this address -- double-check it before sending.")

        await channel.send(content=interaction.user.mention, embed=embed)
        await interaction.response.send_message(f"Ticket opened: {channel.mention}", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TicketsCog(bot))
