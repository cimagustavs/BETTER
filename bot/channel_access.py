"""Free/Silver VIP channel-visibility split (added 2026-12-08, per your "free members should only
see free channels, silver VIP only the silver VIP channels" request, then "Silver + free channels"
once asked whether Silver should also see free). Pure, Discord-free helpers -- bot/client.py's
`sync_channel_access` turns the plan below into real `discord.PermissionOverwrite` calls, same
split as bot/rules.py/bot/invites.py keep for their own gateway-touching logic.

**Scope, deliberately:** only the channels listed in `FREE_CHANNEL_IDS` / `SILVER_CHANNEL_IDS`
(bot/client.py, new env vars) are ever touched -- every other channel (tickets, voice, rules,
Gold VIP's own channels) is left completely alone. Gold VIP channel visibility was never asked
for, and this doesn't manage it -- touching it unasked risks breaking whatever is already
configured by hand on the live server.

**Tier model** (per your explicit answers): free channels stay visible to `@everyone` -- so free
members see them, and so do Silver VIP members, since paid tiers are additive and never see less
than free. Silver channels deny `@everyone` and explicitly allow the Silver VIP role, so only
Silver VIP members (not free members) see them. Net effect: free members see free channels only;
Silver VIP members see free + Silver channels.

Re-applying the same plan is always safe -- Discord's `set_permissions` is idempotent, so
bot/client.py just re-runs this on every `on_ready` (including reconnects) rather than needing a
one-time-only guard like `ensure_rules_posted`'s rules_state.json. That also makes it self-healing:
if someone edits a managed channel's permissions by hand in between, the next reconnect corrects
it back.
"""
from __future__ import annotations


def parse_channel_ids(raw: str | None) -> list[int]:
    """Comma-separated channel IDs from an env var -- unset/empty -> [], same "optional, no-op
    when unset" convention as every other channel-ID env var in this codebase."""
    if not raw:
        return []
    return [int(piece) for piece in raw.split(",") if piece.strip()]


def access_plan(free_channel_ids: list[int], silver_channel_ids: list[int]) -> list[tuple[int, str, bool]]:
    """The full set of (channel_id, target, allow_view) permission-overwrite actions needed to
    realize the free/silver tier split -- pure data, independent of discord.py and of whether a
    Silver VIP role is actually configured. `target` is "default_role" (bot/client.py's alias for
    `guild.default_role`, i.e. `@everyone`) or "silver_role"; bot/client.py skips any "silver_role"
    action if `SILVER_VIP_ROLE_ID` isn't set, same as every other optional-role convention here.

    A channel listed in both env vars is treated as silver-only (silver's two actions are appended
    after free's, so they win) -- an unlikely but possible misconfiguration, not a crash."""
    plan: list[tuple[int, str, bool]] = []
    for channel_id in free_channel_ids:
        plan.append((channel_id, "default_role", True))
    for channel_id in silver_channel_ids:
        plan.append((channel_id, "default_role", False))
        plan.append((channel_id, "silver_role", True))
    return plan
