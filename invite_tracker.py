"""Gateway-based invite tracker. Watches member joins, attributes each join to the invite that
was used (by diffing invite use-counts), tallies invites per inviter, and grants a reward role
once an inviter reaches the threshold (default: 5 invites -> VIP Silver).

"Invites" here means *retained* invites: a join increments the inviter's count, but if that
invitee later leaves, the count is decremented back. This needs a persisted invitee->inviter
map (the invite-diff trick that attributes a join only works at join time, not on leave). A
reward already granted is never clawed back if the count later dips below threshold — only
future reward eligibility depends on the live count.

Also posts (once, ever) a rules+basic-info message with a persistent "I Agree" button
(`bot/rules.py`, shared with `bot/client.py`) to `RULES_CHANNEL_ID` -- added 2026-12-08, per your
request, REPLACING an earlier version of this file that granted `COMMUNITY_ROLE_ID` automatically
on join. That role is now granted only when a member clicks the button, never on join itself.

Requires the privileged Server Members intent (enable it in the Discord Developer Portal).
Runs on its own gateway connection; the betting poller runs in a separate thread.
"""
import os
import json

import discord

from bot.rules import RulesAgreeView, build_rules_embeds, load_rules_state, save_rules_state

GUILD_ID = int(os.environ["GUILD_ID"])
INVITE_REWARD_ROLE_ID = int(os.environ["INVITE_REWARD_ROLE_ID"])
INVITE_THRESHOLD = int(os.environ.get("INVITE_THRESHOLD", "5"))
ANNOUNCE_CHANNEL_ID = os.environ.get("INVITE_ANNOUNCE_CHANNEL_ID")  # optional
# Community role (added 2026-12-08, per your request): granted via the rules-agreement gate below
# (bot/rules.py's "I Agree" button) rather than automatically on join -- independent of the
# invite-attribution/reward logic below, which only ever rewards the INVITER once they hit
# INVITE_THRESHOLD. Optional: unset means the "I Agree" button just tells the clicker it isn't
# configured yet.
COMMUNITY_ROLE_ID = int(os.environ["COMMUNITY_ROLE_ID"]) if os.environ.get("COMMUNITY_ROLE_ID") else None
# Channel the rules+button message is auto-posted to, once, ever (state tracked in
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

    client = discord.Client(intents=intents)
    cache = {}                  # invite code -> uses (snapshot)
    state = _load_state()
    counts = state["counts"]       # inviter_id (str) -> retained invite count
    invitees = state["invitees"]   # invitee_id (str) -> inviter_id credited for them
    rules_view = RulesAgreeView(COMMUNITY_ROLE_ID)

    async def refresh_cache(guild):
        try:
            cache.clear()
            for inv in await guild.invites():
                cache[inv.code] = inv.uses or 0
        except discord.Forbidden:
            print("[invites] missing Manage Server permission to read invites")

    async def ensure_rules_posted():
        """Posts the rules+button message to RULES_CHANNEL_ID exactly once, ever -- tracked in
        rules_state.json so a restart never re-posts it."""
        if not RULES_CHANNEL_ID:
            return
        if load_rules_state(RULES_STATE_PATH).get("posted"):
            return
        channel = client.get_channel(int(RULES_CHANNEL_ID))
        if channel is None:
            return
        english, latvian = build_rules_embeds()
        try:
            message = await channel.send(
                embeds=[discord.Embed.from_dict(english), discord.Embed.from_dict(latvian)],
                view=rules_view,
            )
        except discord.Forbidden:
            print("[invites] missing permission to post rules message")
            return
        save_rules_state(
            {"posted": True, "channel_id": RULES_CHANNEL_ID, "message_id": message.id}, RULES_STATE_PATH,
        )

    @client.event
    async def on_ready():
        guild = client.get_guild(GUILD_ID)
        if guild:
            await refresh_cache(guild)
        client.add_view(rules_view)  # re-register on every start so old clicks keep working
        await ensure_rules_posted()
        print(f"[invites] tracker online as {client.user} — {len(cache)} invites cached, "
              f"reward at {INVITE_THRESHOLD} -> role {INVITE_REWARD_ROLE_ID}, "
              f"rules gate -> role {COMMUNITY_ROLE_ID}")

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
