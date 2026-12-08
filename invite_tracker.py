"""Gateway-based invite tracker. Watches member joins, attributes each join to the invite that
was used (by diffing invite use-counts), tallies invites per inviter, and grants a reward role
once an inviter reaches the threshold (default: 5 invites -> VIP Silver).

"Invites" here means *retained* invites: a join increments the inviter's count, but if that
invitee later leaves, the count is decremented back. This needs a persisted invitee->inviter
map (the invite-diff trick that attributes a join only works at join time, not on leave). A
reward already granted is never clawed back if the count later dips below threshold — only
future reward eligibility depends on the live count.

Also posts (once, ever) a rules+basic-info message to `RULES_CHANNEL_ID` that members react to with
✅ to get `COMMUNITY_ROLE_ID` (`bot/rules.py`, shared with `bot/client.py`) -- added 2026-12-08, per
your request, REPLACING an earlier version of this file that granted that role automatically on
join, and REPLACING a same-day "I Agree" button version of the reaction gate itself: a button click
is a Discord *interaction*, bound by a hard 3-second acknowledgment deadline, and two separate bugs
in meeting that deadline were found and fixed in production yet the same failure kept recurring --
pointing at something more fundamental than either fix addressed. A raw reaction add has no such
deadline at all, so there's nothing left in this class of bug to keep chasing.

Requires the privileged Server Members intent (enable it in the Discord Developer Portal).
Runs on its own gateway connection; the betting poller runs in a separate thread.
"""
import os
import json

import discord

from bot.rules import (
    RULES_AGREE_EMOJI, agree_outcome, build_rules_embeds, is_agree_reaction, load_rules_state,
    save_rules_state,
)

GUILD_ID = int(os.environ["GUILD_ID"])
INVITE_REWARD_ROLE_ID = int(os.environ["INVITE_REWARD_ROLE_ID"])
INVITE_THRESHOLD = int(os.environ.get("INVITE_THRESHOLD", "5"))
ANNOUNCE_CHANNEL_ID = os.environ.get("INVITE_ANNOUNCE_CHANNEL_ID")  # optional
# Community role (added 2026-12-08, per your request): granted via the rules-agreement gate below
# (reacting ✅ to the rules message) rather than automatically on join -- independent of the
# invite-attribution/reward logic below, which only ever rewards the INVITER once they hit
# INVITE_THRESHOLD. Optional: unset means reacting is a no-op.
COMMUNITY_ROLE_ID = int(os.environ["COMMUNITY_ROLE_ID"]) if os.environ.get("COMMUNITY_ROLE_ID") else None
# Channel the rules+reaction message is auto-posted to, once, ever (state tracked in
# rules_state.json below). Optional: unset means no rules message is posted.
RULES_CHANNEL_ID = os.environ.get("RULES_CHANNEL_ID")

STATE_DIR = os.environ.get("STATE_DIR", "/data")
INVITE_STATE_PATH = os.path.join(STATE_DIR, "invites.json")
RULES_STATE_PATH = os.path.join(STATE_DIR, "rules_state.json")


def _load_state():
    try:
        with open(INVITE_STATE_PATH) as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    # Back-compat: older deploys persisted a flat {inviter_id: count} dict at the top level.
    if "counts" not in data:
        data = {"counts": data}
    data.setdefault("counts", {})
    data.setdefault("invitees", {})  # invitee_id (str) -> inviter_id credited for them
    return data


def _save_state(state):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        tmp = INVITE_STATE_PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(state, f)
        os.replace(tmp, INVITE_STATE_PATH)
    except OSError as e:
        print(f"[invites] save failed (is STATE_DIR a writable volume?): {e}")


def run_invite_bot(token):
    intents = discord.Intents.none()
    intents.guilds = True
    intents.members = True  # privileged — enable "Server Members Intent" in the dev portal
    intents.reactions = True  # needed for on_raw_reaction_add below; not privileged

    client = discord.Client(intents=intents)
    cache = {}                  # invite code -> uses (snapshot)
    state = _load_state()
    counts = state["counts"]       # inviter_id (str) -> retained invite count
    invitees = state["invitees"]   # invitee_id (str) -> inviter_id credited for them

    async def refresh_cache(guild):
        try:
            cache.clear()
            for inv in await guild.invites():
                cache[inv.code] = inv.uses or 0
        except discord.Forbidden:
            print("[invites] missing Manage Server permission to read invites")

    async def ensure_rules_posted():
        """Posts the rules+reaction message to RULES_CHANNEL_ID exactly once, ever -- tracked in
        rules_state.json so a restart never re-posts it. The "mechanism" check is a one-time
        migration: older state from the button-era gate lacks it, so the first run after this
        change posts a fresh reaction-based message rather than treating the old one as current
        (the old message's button no longer does anything -- delete it manually in Discord once
        the new message is up)."""
        if not RULES_CHANNEL_ID:
            return
        existing = load_rules_state(RULES_STATE_PATH)
        if existing.get("posted") and existing.get("mechanism") == "reaction":
            return
        channel = client.get_channel(int(RULES_CHANNEL_ID))
        if channel is None:
            return
        english, latvian = build_rules_embeds()
        try:
            message = await channel.send(
                embeds=[discord.Embed.from_dict(english), discord.Embed.from_dict(latvian)],
            )
            await message.add_reaction(RULES_AGREE_EMOJI)
        except discord.Forbidden:
            print("[invites] missing permission to post rules message / add its reaction")
            return
        save_rules_state(
            {
                "posted": True, "mechanism": "reaction",
                "channel_id": RULES_CHANNEL_ID, "message_id": message.id,
            },
            RULES_STATE_PATH,
        )

    @client.event
    async def on_ready():
        guild = client.get_guild(GUILD_ID)
        if guild:
            await refresh_cache(guild)
        await ensure_rules_posted()
        print(f"[invites] tracker online as {client.user} — {len(cache)} invites cached, "
              f"reward at {INVITE_THRESHOLD} -> role {INVITE_REWARD_ROLE_ID}, "
              f"rules gate -> role {COMMUNITY_ROLE_ID}")

    @client.event
    async def on_raw_reaction_add(payload: discord.RawReactionActionEvent):
        if payload.guild_id != GUILD_ID:
            return
        rules_message_id = load_rules_state(RULES_STATE_PATH).get("message_id")
        is_bot = payload.member.bot if payload.member else True
        if not is_agree_reaction(payload.message_id, rules_message_id, str(payload.emoji), is_bot):
            return
        guild = client.get_guild(GUILD_ID)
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
            print(f"[invites] granted community role to {member} via rules reaction")
        except discord.Forbidden:
            print("[invites] missing permission/role hierarchy to assign community role")

    @client.event
    async def on_invite_create(invite):
        cache[invite.code] = invite.uses or 0

    @client.event
    async def on_invite_delete(invite):
        cache.pop(invite.code, None)

    @client.event
    async def on_member_join(member):
        if member.guild.id != GUILD_ID or member.bot:
            return

        try:
            current = await member.guild.invites()
        except discord.Forbidden:
            return

        # Find which invite's use-count went up since our last snapshot.
        inviter = None
        for inv in current:
            prev = cache.get(inv.code, 0)
            if (inv.uses or 0) > prev:
                inviter = inv.inviter
            cache[inv.code] = inv.uses or 0

        if inviter is None or inviter.bot:
            return

        key = str(inviter.id)
        counts[key] = counts.get(key, 0) + 1
        invitees[str(member.id)] = key
        _save_state(state)
        n = counts[key]

        role = member.guild.get_role(INVITE_REWARD_ROLE_ID)
        role_name = role.name if role else "the reward role"
        log_ch = member.guild.get_channel(int(ANNOUNCE_CHANNEL_ID)) if ANNOUNCE_CHANNEL_ID else None

        # Live progress log on every attributed join.
        if log_ch:
            await log_ch.send(
                f"🔗 {member.mention} joined — invited by **{inviter.display_name}** "
                f"(**{n}/{INVITE_THRESHOLD}** toward {role_name})"
            )

        # Reward once they reach the threshold.
        if n >= INVITE_THRESHOLD and role:
            inviter_member = member.guild.get_member(inviter.id)
            if inviter_member and role not in inviter_member.roles:
                try:
                    await inviter_member.add_roles(role, reason=f"Reached {INVITE_THRESHOLD} invites")
                    print(f"[invites] granted reward role to {inviter} ({n} invites)")
                    if log_ch:
                        await log_ch.send(
                            f"🎉 {inviter.mention} just hit **{INVITE_THRESHOLD} invites** "
                            f"and unlocked **{role.name}**! Invite friends to earn it too."
                        )
                except discord.Forbidden:
                    print("[invites] missing permission / role hierarchy to assign reward role")

    @client.event
    async def on_member_remove(member):
        if member.guild.id != GUILD_ID or member.bot:
            return
        inviter_key = invitees.pop(str(member.id), None)
        if inviter_key is None:
            return  # joined before this tracker ran, or inviter couldn't be attributed

        counts[inviter_key] = max(0, counts.get(inviter_key, 0) - 1)
        _save_state(state)
        n = counts[inviter_key]

        log_ch = member.guild.get_channel(int(ANNOUNCE_CHANNEL_ID)) if ANNOUNCE_CHANNEL_ID else None
        if log_ch:
            inviter_member = member.guild.get_member(int(inviter_key))
            inviter_name = inviter_member.display_name if inviter_member else "their inviter"
            await log_ch.send(
                f"📉 {member.display_name} left — **{inviter_name}**'s retained invites "
                f"now **{n}/{INVITE_THRESHOLD}**"
            )

    client.run(token, log_handler=None)
