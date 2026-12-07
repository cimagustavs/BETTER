"""`/bankroll show` / `/bankroll set <amount>` -- a per-user tracked balance (`Bankroll` +
`BankrollLedger`, PLAN.md's schema sketch calls these "optional per-user tracking"). `kelly_stake`
on a `Pick` is a FRACTION of bankroll (see `models.kelly.stake_fraction`'s own docstring), so a
user needs a recorded bankroll for that fraction to mean an actual currency amount -- this command
is what lets `/picks`/`/match` eventually show "stake $X" instead of just "stake 2.5%" for a user
who's set one. Every change is ledgered (`BankrollLedger`), never a silent balance overwrite.
"""
from __future__ import annotations

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.orm import Session

from db.models import Bankroll, BankrollLedger
from db.session import get_session


def get_balance(db: Session, user_id: str) -> float:
    row = db.get(Bankroll, user_id)
    return row.balance if row else 0.0


def set_balance(db: Session, user_id: str, amount: float, reason: str = "manual_set") -> float:
    row = db.get(Bankroll, user_id)
    previous = row.balance if row else 0.0
    if row is None:
        row = Bankroll(user_id=user_id, balance=amount)
        db.add(row)
    else:
        row.balance = amount
    db.add(BankrollLedger(user_id=user_id, delta=amount - previous, reason=reason))
    db.commit()
    return amount


class BankrollCog(commands.GroupCog, name="bankroll"):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="show", description="Show your tracked bankroll balance")
    async def show(self, interaction: discord.Interaction) -> None:
        db = get_session()
        try:
            balance = get_balance(db, str(interaction.user.id))
        finally:
            db.close()
        await interaction.response.send_message(f"Your tracked bankroll: `{balance:.2f}`", ephemeral=True)

    @app_commands.command(name="set", description="Set your tracked bankroll balance")
    @app_commands.describe(amount="New bankroll balance")
    async def set(self, interaction: discord.Interaction, amount: float) -> None:
        if amount < 0:
            await interaction.response.send_message("Bankroll can't be negative.", ephemeral=True)
            return
        db = get_session()
        try:
            set_balance(db, str(interaction.user.id), amount)
        finally:
            db.close()
        await interaction.response.send_message(f"Bankroll set to `{amount:.2f}`.", ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(BankrollCog(bot))
