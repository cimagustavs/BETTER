"""Phase 5's "Discord bot" box: one `discord.py` `commands.Bot` process. PLAN.md's own framing is
"merges today's webhook posting + invite_tracker's gateway client" -- this module is that merge:
`invite_tracker.py`'s join/leave attribution (logic now in `bot/invites.py`, wired here to real
events), real channel posting of generated `Pick` rows (`bot/formatting.py`, replacing
`signal_bot.py`'s webhook posts), the app-command tree Phase 5's slash commands
(`bot/commands/*.py`, a later task) register onto via `setup_hook`, and (added 2026-12-08) the
free/Silver VIP channel-visibility split -- `sync_channel_access`, logic in
`bot/channel_access.py`.

**This is a NEW process, built ALONGSIDE `signal_bot.py`, not instead of it.** Railway's current
production worker (`Procfile: worker: python signal_bot.py`) is untouched -- per the standing
instruction not to change that entrypoint without the user's explicit go-ahead, since it is live
serving real subscribers. `signal_bot.py` never writes to `picks`/`models`/`config` (it has its
own in-memory `posted_signals` dedup and posts via webhooks), so running this alongside it reads
the same Postgres database safely.

**Operational hazard, stated plainly:** `invite_tracker.py`'s gateway connection and this module's
invite-tracking event handlers must never run AT THE SAME TIME against the same `DISCORD_BOT_TOKEN`
-- both would see every join/leave and double-credit invites into the same `invites.json`. This
module is not meant to go live until the invite-tracking half of `signal_bot.py` is switched off,
which is exactly the kind of production cutover the user reviews first (see PLAN.md's Phase 5
section and this repo's standing Railway caution).
"""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone

import discord
from sqlalchemy.orm import Session
from discord.ext import commands, tasks

from bot.channel_access import access_plan, parse_channel_ids
from bot.formatting import format_pick_embed, format_recap_embed
from bot.invites import (
    DEFAULT_INVITE_THRESHOLD, InviteSnapshot, find_new_inviter, load_state, record_join,
    record_leave, refreshed_cache, reward_earned, save_state,
)
from bot.recap import build_recap, render_chart
from bot.rules import (
    RULES_AGREE_EMOJI, agree_outcome, build_rules_embeds, is_agree_reaction, load_rules_state,
    save_rules_state,
)
from db.models import Fixture, Pick
from db.session import get_session
from logging_setup import get_logger

logger = get_logger(__name__)

GUILD_ID = int(os.environ["GUILD_ID"]) if os.environ.get("GUILD_ID") else None
INVITE_REWARD_ROLE_ID = int(os.environ["INVITE_REWARD_ROLE_ID"]) if os.environ.get("INVITE_REWARD_ROLE_ID") else None
# Community role (updated 2026-12-08, per your request, mirrored from invite_tracker.py): granted
# via the rules-agreement gate below (bot/rules.py's reaction on the rules message), not
# automatically on join -- independent of invite attribution/reward below. Optional: unset means
# reacting is a no-op.
COMMUNITY_ROLE_ID = int(os.environ["COMMUNITY_ROLE_ID"]) if os.environ.get("COMMUNITY_ROLE_ID") else None
# Channel the rules+reaction message is auto-posted to, once, ever (state tracked in
# rules_state.json below). Optional: unset means no rules message is posted.
RULES_CHANNEL_ID = os.environ.get("RULES_CHANNEL_ID")
INVITE_THRESHOLD = int(os.environ.get("INVITE_THRESHOLD", str(DEFAULT_INVITE_THRESHOLD)))
INVITE_ANNOUNCE_CHANNEL_ID = os.environ.get("INVITE_ANNOUNCE_CHANNEL_ID")
STATE_DIR = os.environ.get("STATE_DIR", "/data")
INVITE_STATE_PATH = os.path.join(STATE_DIR, "invites.json")
RULES_STATE_PATH = os.path.join(STATE_DIR, "rules_state.json")

# One channel per Pick.tier (added 2026-12-10): a pick never has a choice of channel, only the
# one its own tier maps to, so a gold-confidence edge can't leak into the free channel (or vice
# versa) the way a single shared PICKS_CHANNEL_ID would. Each is independently optional -- a tier
# with no channel configured just has its picks skipped, same "no-op when unset" convention as
# every other channel-ID var above.
FREE_PICKS_CHANNEL_ID = os.environ.get("FREE_PICKS_CHANNEL_ID")
SILVER_PICKS_CHANNEL_ID = os.environ.get("SILVER_PICKS_CHANNEL_ID")
GOLD_PICKS_CHANNEL_ID = os.environ.get("GOLD_PICKS_CHANNEL_ID")
PICKS_CHANNEL_IDS = {
    "free": FREE_PICKS_CHANNEL_ID,
    "silver": SILVER_PICKS_CHANNEL_ID,
    "gold": GOLD_PICKS_CHANNEL_ID,
}
PICK_POST_INTERVAL_SECONDS = int(os.environ.get("PICK_POST_INTERVAL_SECONDS", "60"))

COMMAND_EXTENSIONS = (
    "bot.commands.picks", "bot.commands.match", "bot.commands.record",
    "bot.commands.model", "bot.commands.bankroll", "bot.commands.admin", "bot.commands.health",
    "bot.commands.betslip", "bot.commands.tickets",
)  # bot.commands.fighter deferred along with UFC, per PLAN.md's Open Questions #3

RECAP_CHANNEL_ID = os.environ.get("RECAP_CHANNEL_ID")
RECAP_DAY_OF_WEEK = int(os.environ.get("RECAP_DAY_OF_WEEK", "0"))  # Monday=0, matches datetime.weekday()

# Free/Silver VIP channel-visibility split (added 2026-12-08, per your request -- see
# bot/channel_access.py's own docstring for the full tier model). Optional: left unset, no
# channels are touched, same "no-op when unset" convention as every other channel-ID var above.
SILVER_VIP_ROLE_ID = int(os.environ["SILVER_VIP_ROLE_ID"]) if os.environ.get("SILVER_VIP_ROLE_ID") else None
FREE_CHANNEL_IDS = parse_channel_ids(os.environ.get("FREE_CHANNEL_IDS"))
SILVER_CHANNEL_IDS = parse_channel_ids(os.environ.get("SILVER_CHANNEL_IDS"))


def _unposted_picks(db: Session) -> list[tuple[Pick, Fixture]]:
    """Every generated Pick that hasn't been sent to Discord yet -- `discord_message_id IS NULL`
    is this job's own idempotency key, the posting-side counterpart to `Pick`'s own
    (sport, event_id, market) uniqueness constraint on the generation side: a restart of this bot
    can never double-post. Joined the same way scheduler/settlement.py joins Pick to Fixture."""
    return (
        db.query(Pick, Fixture)
        .join(Fixture, Fixture.source_event_id == Pick.event_id)
        .filter(Pick.discord_message_id.is_(None))
        .all()
    )


async def post_due_picks(bot, db: Session) -> int:
    """Posts every unposted Pick to its own tier's channel (`PICKS_CHANNEL_IDS[pick.tier]`) --
    never a shared channel, so a gold-confidence pick can't leak into the free channel. Returns
    how many were posted -- 0 is the normal "nothing new" outcome (no channel configured for that
    tier, channel not cached yet, or nothing pending), never an error."""
    n = 0
    for pick, fixture in _unposted_picks(db):
        channel_id = PICKS_CHANNEL_IDS.get(pick.tier)
        if not channel_id:
            continue
        channel = bot.get_channel(int(channel_id))
        if channel is None:
            logger.warning(
                "picks channel not found/not cached",
                extra={"fields": {"tier": pick.tier, "channel_id": channel_id}},
            )
            continue
        embed_dict = format_pick_embed(
            competition_name=fixture.competition_name, home_team=fixture.home_name,
            away_team=fixture.away_name, kickoff_utc=fixture.kickoff_utc, market=pick.market,
            model_prob=pick.model_prob, book_price=pick.book_price, book_name=pick.book_name,
            edge=pick.edge, kelly_stake=pick.kelly_stake, tier=pick.tier,
        )
        message = await channel.send(embed=discord.Embed.from_dict(embed_dict))
        pick.discord_message_id = str(message.id)
        n += 1
    db.commit()
    return n


async def post_weekly_recap(bot, db: Session) -> bool:
    """Posts the weekly P/L recap (chart + summary) to `RECAP_CHANNEL_ID`. Returns whether it
    actually posted -- False is the normal "no channel configured, or channel not cached yet"
    outcome, never an error."""
    if not RECAP_CHANNEL_ID:
        return False
    channel = bot.get_channel(int(RECAP_CHANNEL_ID))
    if channel is None:
        logger.warning("RECAP_CHANNEL_ID not found/not cached", extra={"fields": {"channel_id": RECAP_CHANNEL_ID}})
        return False

    stats, series = build_recap(db)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
        chart_path = f.name
    try:
        render_chart(series, chart_path)
        await channel.send(
            embed=discord.Embed.from_dict(format_recap_embed(stats)),
            file=discord.File(chart_path, filename="recap.png"),
        )
    finally:
        os.remove(chart_path)
    return True


async def ensure_rules_posted(bot) -> bool:
    """Posts the rules+reaction message to `RULES_CHANNEL_ID` exactly once, ever -- tracked in
    rules_state.json so a restart never re-posts it. The "mechanism" check is a one-time
    migration: older state from the button-era gate lacks it, so the first run after that change
    posts a fresh reaction-based message rather than treating the old one as current (the old
    message's button no longer does anything -- delete it manually in Discord once the new
    message is up). Returns whether it actually posted -- False is the normal "no channel
    configured, channel not cached yet, or already posted" outcome, never an error."""
    if not RULES_CHANNEL_ID:
        return False
    existing = load_rules_state(RULES_STATE_PATH)
    if existing.get("posted") and existing.get("mechanism") == "reaction":
        return False
    channel = bot.get_channel(int(RULES_CHANNEL_ID))
    if channel is None:
        logger.warning("RULES_CHANNEL_ID not found/not cached", extra={"fields": {"channel_id": RULES_CHANNEL_ID}})
        return False

    english, latvian = build_rules_embeds()
    try:
        message = await channel.send(
            embeds=[discord.Embed.from_dict(english), discord.Embed.from_dict(latvian)],
        )
        await message.add_reaction(RULES_AGREE_EMOJI)
    except discord.Forbidden:
        logger.warning("missing permission to post rules message / add its reaction", extra={"fields": {}})
        return False
    save_rules_state(
        {
            "posted": True, "mechanism": "reaction",
            "channel_id": RULES_CHANNEL_ID, "message_id": message.id,
        },
        RULES_STATE_PATH,
    )
    return True


async def sync_channel_access(bot) -> int:
    """Re-applies the free/silver channel-visibility split (bot/channel_access.py's `access_plan`)
    on every call. Safe and idempotent to re-run repeatedly -- the same end state each time -- so
    `on_ready` just calls this on every connect/reconnect rather than needing a one-time guard like
    `ensure_rules_posted`'s rules_state.json; that also makes it self-healing if a managed channel's
    permissions were edited by hand in between. Returns how many permission-overwrite calls
    actually went through -- 0 is the normal "nothing configured yet" outcome, never an error."""
    if not FREE_CHANNEL_IDS and not SILVER_CHANNEL_IDS:
        return 0
    guild = bot.get_guild(GUILD_ID) if GUILD_ID else None
    if guild is None:
        return 0

    targets = {
        "default_role": guild.default_role,
        "silver_role": guild.get_role(SILVER_VIP_ROLE_ID) if SILVER_VIP_ROLE_ID else None,
    }
    n = 0
    for channel_id, target_key, allow in access_plan(FREE_CHANNEL_IDS, SILVER_CHANNEL_IDS):
        target = targets[target_key]
        if target is None:
            continue
        channel = guild.get_channel(channel_id)
        if channel is None:
            logger.warning("channel-access channel not found/not cached", extra={"fields": {"channel_id": channel_id}})
            continue
        try:
            await channel.set_permissions(target, view_channel=allow)
            n += 1
        except discord.Forbidden:
            logger.warning(
                "missing Manage Channel permission to sync channel access",
                extra={"fields": {"channel_id": channel_id}},
            )
    return n


def _snapshot_invites(invites) -> list[InviteSnapshot]:
    return [
        InviteSnapshot(
            code=inv.code, uses=inv.uses or 0,
            inviter_id=inv.inviter.id if inv.inviter else None,
            inviter_is_bot=bool(inv.inviter and inv.inviter.bot),
        )
        for inv in invites
    ]


class BetterBot(commands.Bot):
    """Loads the slash-command cogs and syncs the app-command tree once, in `setup_hook` --
    discord.py's documented place for this, called once before the gateway connects (not on every
    `on_ready`, which can fire more than once per process over a reconnect)."""

    async def setup_hook(self) -> None:
        for extension in COMMAND_EXTENSIONS:
            await self.load_extension(extension)
        await self.tree.sync()


def build_bot() -> commands.Bot:
    """Constructs the merged Bot -- does not connect. Safe to call without any Discord env vars
    set (e.g. from tests); GUILD_ID/INVITE_REWARD_ROLE_ID resolve to None and the invite-tracking
    handlers simply no-op, same as `signal_bot.py`'s own "invites_configured" check today."""
    intents = discord.Intents.none()
    intents.guilds = True
    intents.members = True  # privileged -- enable "Server Members Intent" in the dev portal
    intents.reactions = True  # needed for on_raw_reaction_add below; not privileged

    bot = BetterBot(command_prefix="!", intents=intents)  # prefix unused: app commands only
    bot.invite_cache = {}
    bot.invite_state = load_state(INVITE_STATE_PATH)
    bot.last_recap_date = None

    @tasks.loop(seconds=PICK_POST_INTERVAL_SECONDS)
    async def post_due_picks_loop():
        db = get_session()
        try:
            posted = await post_due_picks(bot, db)
            if posted:
                logger.info("posted picks to discord", extra={"fields": {"count": posted}})
        finally:
            db.close()

    @tasks.loop(hours=24)
    async def weekly_recap_loop():
        now = datetime.now(timezone.utc)
        if now.weekday() != RECAP_DAY_OF_WEEK or bot.last_recap_date == now.date():
            return
        db = get_session()
        try:
            if await post_weekly_recap(bot, db):
                bot.last_recap_date = now.date()
                logger.info("posted weekly recap", extra={"fields": {}})
        finally:
            db.close()

    @bot.event
    async def on_ready():
        guild = bot.get_guild(GUILD_ID) if GUILD_ID else None
        if guild is not None:
            try:
                bot.invite_cache = refreshed_cache(_snapshot_invites(await guild.invites()))
            except discord.Forbidden:
                logger.warning("missing Manage Server permission to read invites", extra={"fields": {}})
        if not post_due_picks_loop.is_running():
            post_due_picks_loop.start()
        if not weekly_recap_loop.is_running():
            weekly_recap_loop.start()
        await ensure_rules_posted(bot)
        await sync_channel_access(bot)
        logger.info(
            "bot ready",
            extra={"fields": {"user": str(bot.user), "invites_cached": len(bot.invite_cache)}},
        )

    @bot.event
    async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
        if GUILD_ID is None or payload.guild_id != GUILD_ID:
            return
        rules_message_id = load_rules_state(RULES_STATE_PATH).get("message_id")
        is_bot = payload.member.bot if payload.member else True
        if not is_agree_reaction(payload.message_id, rules_message_id, str(payload.emoji), is_bot):
            return
        guild = bot.get_guild(GUILD_ID)
        if guild is None:
            return
        member = payload.member or guild.get_member(payload.user_id)
        if member is None:
            return
        role = guild.get_role(COMMUNITY_ROLE_ID) if COMMUNITY_ROLE_ID else None
        already_has_role = bool(role and role in member.roles)
        if agree_outcome(role is not None, already_has_role) != "granted":
            return
        try:
            await member.add_roles(role, reason="Agreed to community rules (reaction)")
            logger.info("granted community role via rules reaction", extra={"fields": {"member": str(member)}})
        except discord.Forbidden:
            logger.warning(
                "missing permission/role hierarchy to assign community role", extra={"fields": {}},
            )

    @bot.event
    async def on_invite_create(invite):
        bot.invite_cache[invite.code] = invite.uses or 0

    @bot.event
    async def on_invite_delete(invite):
        bot.invite_cache.pop(invite.code, None)

    @bot.event
    async def on_member_join(member):
        if GUILD_ID is None or member.guild.id != GUILD_ID or member.bot:
            return

        try:
            current = await member.guild.invites()
        except discord.Forbidden:
            return

        snapshots = _snapshot_invites(current)
        inviter_id = find_new_inviter(bot.invite_cache, snapshots)
        bot.invite_cache = refreshed_cache(snapshots)
        if inviter_id is None:
            return

        count = record_join(bot.invite_state, inviter_id, member.id)
        save_state(bot.invite_state, INVITE_STATE_PATH)

        role = member.guild.get_role(INVITE_REWARD_ROLE_ID) if INVITE_REWARD_ROLE_ID else None
        inviter = member.guild.get_member(inviter_id)
        log_ch = member.guild.get_channel(int(INVITE_ANNOUNCE_CHANNEL_ID)) if INVITE_ANNOUNCE_CHANNEL_ID else None

        if log_ch:
            role_name = role.name if role else "the reward role"
            inviter_name = inviter.display_name if inviter else str(inviter_id)
            await log_ch.send(
                f"\U0001f517 {member.mention} joined — invited by **{inviter_name}** "
                f"(**{count}/{INVITE_THRESHOLD}** toward {role_name})"
            )

        if reward_earned(count, INVITE_THRESHOLD) and role and inviter is not None and role not in inviter.roles:
            try:
                await inviter.add_roles(role, reason=f"Reached {INVITE_THRESHOLD} invites")
                if log_ch:
                    await log_ch.send(
                        f"\U0001f389 {inviter.mention} just hit **{INVITE_THRESHOLD} invites** "
                        f"and unlocked **{role.name}**! Invite friends to earn it too."
                    )
            except discord.Forbidden:
                logger.warning("missing permission/role hierarchy to assign reward role", extra={"fields": {}})

    @bot.event
    async def on_member_remove(member):
        if GUILD_ID is None or member.guild.id != GUILD_ID or member.bot:
            return
        result = record_leave(bot.invite_state, member.id)
        if result is None:
            return
        inviter_id, count = result
        save_state(bot.invite_state, INVITE_STATE_PATH)

        log_ch = member.guild.get_channel(int(INVITE_ANNOUNCE_CHANNEL_ID)) if INVITE_ANNOUNCE_CHANNEL_ID else None
        if log_ch:
            inviter_member = member.guild.get_member(inviter_id)
            inviter_name = inviter_member.display_name if inviter_member else "their inviter"
            await log_ch.send(
                f"\U0001f4c9 {member.display_name} left — **{inviter_name}**'s retained "
                f"invites now **{count}/{INVITE_THRESHOLD}**"
            )

    return bot


def main() -> None:
    token = os.environ["DISCORD_BOT_TOKEN"]
    build_bot().run(token, log_handler=None)


if __name__ == "__main__":
    main()
