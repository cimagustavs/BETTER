"""`/match home_team away_team` -- the full multi-market spread for one upcoming fixture, via
`models.live.predict_live_match` and `bot.formatting.format_match_embed`. Deliberately scoped to
an already-ingested, already-scheduled fixture (not an arbitrary hypothetical pairing): looking a
real fixture up first means the reply always carries a real kickoff time, and "no such fixture"
is reported honestly instead of silently predicting a match that was never actually scheduled.

Searches every competition in `scheduler.picks.TRACKED_COMPETITION_CODES` (added 2026-12-08, per
your "I want every big league to be posted" request), not just Premier League -- once picks post
for other big leagues, a user asking `/match` for one of those fixtures must find it, and the
matched fixture's own `competition_code` (not a guessed one) is what gets passed to
`predict_live_match`.
"""
from __future__ import annotations

from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy.orm import Session

from bot.formatting import format_match_embed
from db.models import Fixture
from db.session import get_session
from models.live import predict_live_match
from scheduler.picks import TRACKED_COMPETITION_CODES


def find_upcoming_fixture(db: Session, home_team: str, away_team: str) -> Fixture | None:
    now = datetime.now(timezone.utc)
    return (
        db.query(Fixture)
        .filter(
            Fixture.competition_code.in_(TRACKED_COMPETITION_CODES), Fixture.status == "SCHEDULED",
            Fixture.home_name == home_team, Fixture.away_name == away_team,
            Fixture.kickoff_utc >= now,
        )
        .order_by(Fixture.kickoff_utc.asc())
        .first()
    )


def build_match_reply(db: Session, home_team: str, away_team: str) -> dict | str:
    """A ready embed dict, or a plain string explaining why one couldn't be built -- the caller
    decides how to send either (an embed via `discord.Embed.from_dict`, a string as plain text)."""
    fixture = find_upcoming_fixture(db, home_team, away_team)
    if fixture is None:
        return f"No upcoming fixture found for {home_team} vs {away_team}."

    prediction = predict_live_match(db, fixture.competition_code, home_team, away_team)
    if prediction is None:
        return (
            "Not enough data to predict this fixture yet -- either there's no champion model for "
            "this competition, or one of these teams doesn't have enough match history."
        )

    return format_match_embed(
        competition_name=fixture.competition_name, home_team=home_team, away_team=away_team,
        kickoff_utc=fixture.kickoff_utc, prediction=prediction,
    )


class MatchCog(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @app_commands.command(name="match", description="Show the full prediction for an upcoming match")
    @app_commands.describe(home_team="Home team name, exactly as ingested", away_team="Away team name")
    async def match(self, interaction: discord.Interaction, home_team: str, away_team: str) -> None:
        db = get_session()
        try:
            reply = build_match_reply(db, home_team, away_team)
        finally:
            db.close()

        if isinstance(reply, str):
            await interaction.response.send_message(reply, ephemeral=True)
        else:
            await interaction.response.send_message(embed=discord.Embed.from_dict(reply))


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(MatchCog(bot))
