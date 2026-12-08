"""The rules-agreement gate: a persistent "I Agree" button on a posted embed (English first, then
Latvian) that grants the community role once a member clicks it -- added 2026-12-08, per your
request, REPLACING the previous behavior (both `invite_tracker.py` and `bot/client.py` used to
grant `COMMUNITY_ROLE_ID` unconditionally on join; neither does that anymore).

Shared by both `invite_tracker.py` (the live gateway client `signal_bot.py` actually runs) and
`bot/client.py` (the new, not-yet-cut-over pipeline) so the wording, the button, and the click
logic can't drift between the two -- each file only wires its own `on_ready`/`setup_hook`
(fetching its own configured channel, loading its own state file).

The embed content below is a DRAFT template, not your exact wording -- you asked for a generic
starting point to edit, not for your server's real rules. Review and adjust the numbered rules
(and the Latvian translation) before this goes live for real.
"""
from __future__ import annotations

import json
import os

import discord

RULES_BUTTON_CUSTOM_ID = "rules_agree_button"


def agree_outcome(role_exists: bool, already_has_role: bool) -> str:
    """One of "no_role_configured", "already_member", "granted" -- the three outcomes an "I Agree"
    click can have. Pulled out of the button callback so it's testable without a live
    discord.Interaction."""
    if not role_exists:
        return "no_role_configured"
    if already_has_role:
        return "already_member"
    return "granted"


# Reuses the exact responsible-gambling wording from bot/formatting.py's DISCLAIMER (shown on
# every pick there) rather than inventing new phrasing, since this is the same server.
_DISCLAIMER_EN = (
    "For informational purposes only, not financial advice. These are model probabilities, not "
    "certainties. Never stake more than you can afford to lose. 18+. If gambling is affecting you "
    "negatively: ncpgambling.org/chat or call 1-800-522-4700 (US), or begambleaware.org."
)
_DISCLAIMER_LV = (
    "Tikai informatīviem nolūkiem, nevis finanšu konsultācija. Šīs ir modeļa varbūtības, nevis "
    "garantijas. Nekad nelieciet likmē vairāk, nekā varat atļauties zaudēt. Tikai no 18 gadu "
    "vecuma. Ja azartspēles negatīvi ietekmē jūsu dzīvi: begambleaware.org."
)


def build_rules_embeds() -> tuple[dict, dict]:
    """(english_embed, latvian_embed) -- two embeds on one message, English first per your
    request. DRAFT content: standard community-conduct rules plus this server's own
    responsible-gambling disclaimer, since it's a sports-betting community."""
    english = {
        "title": "\U0001F4DC Welcome — Rules & Basic Info",
        "color": 0x3498DB,
        "description": (
            "Please read before you get access to the rest of the server.\n\n"
            "**Rules**\n"
            "1️⃣ Be respectful — no harassment, hate speech, or personal attacks.\n"
            "2️⃣ No spam, self-promotion, or advertising without permission.\n"
            "3️⃣ Keep discussion in the right channels.\n"
            "4️⃣ You must be 18+ to be here — this is a sports-betting community.\n"
            "5️⃣ Don't share paid/VIP content outside this server.\n"
            "6️⃣ Follow Discord's own Terms of Service and Community Guidelines.\n\n"
            "**About this server**\n"
            "We post statistical sports predictions (football, more to come) across Free, Silver, "
            "and Gold tiers. Every tip comes from a model's calculated probability — never a "
            "guarantee.\n\n"
            f"⚠️ {_DISCLAIMER_EN}\n\n"
            "Click **I Agree** below to confirm you've read this and get access."
        ),
    }
    latvian = {
        "title": "\U0001F4DC Laipni lūdzam — noteikumi un pamatinformācija",
        "color": 0x2ECC71,
        "description": (
            "Lūdzu, izlasiet, pirms iegūstat piekļuvi pārējam serverim.\n\n"
            "**Noteikumi**\n"
            "1️⃣ Esiet pieklājīgi — bez aizskaršanas, naida runas vai personīgiem "
            "uzbrukumiem.\n"
            "2️⃣ Bez mēstulēm (spama), pašreklāmas vai reklāmas bez atļaujas.\n"
            "3️⃣ Diskutējiet atbilstošajos kanālos.\n"
            "4️⃣ Jābūt vismaz 18 gadus vecam — šī ir sporta likmju kopiena.\n"
            "5️⃣ Nedalieties ar maksas/VIP saturu ārpus šī servera.\n"
            "6️⃣ Ievērojiet Discord lietošanas noteikumus un kopienas vadlīnijas.\n\n"
            "**Par šo serveri**\n"
            "Mēs publicējam statistiskas sporta prognozes (futbols, vēlāk vairāk) "
            "Free, Silver un Gold līmeņos. Katrs padoms balstās uz modeļa aprēķināto "
            "varbūtību — tā nekad nav garantija.\n\n"
            f"⚠️ {_DISCLAIMER_LV}\n\n"
            "Nospiediet **Piekrītu** zemāk, lai apstiprinātu, ka esat izlasījis šo, un "
            "iegūtu piekļuvi."
        ),
    }
    return english, latvian


def load_rules_state(path: str) -> dict:
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def save_rules_state(state: dict, path: str) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, path)


class RulesAgreeView(discord.ui.View):
    """Persistent (`timeout=None` + a fixed `custom_id`) -- must be re-registered via
    `client.add_view(...)`/`bot.add_view(...)` on every process start so clicks on an
    already-posted message keep working after a restart, discord.py's documented pattern for a
    button that has to outlive a single bot session."""

    def __init__(self, community_role_id: int | None):
        super().__init__(timeout=None)
        self.community_role_id = community_role_id

    @discord.ui.button(
        label="✅ I Agree / Piekrītu", style=discord.ButtonStyle.success,
        custom_id=RULES_BUTTON_CUSTOM_ID,
    )
    async def agree(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        # Deferred FIRST, before add_roles below -- that's a real Discord API round-trip, and
        # acking only after it completes (the original bug here) means any slip past Discord's
        # 3-second interaction deadline (cold start, rate limit, a slow network tick) times the
        # click out with zero feedback: "The application didn't respond in time", no exception
        # raised on our side to even catch. Deferring immediately removes that deadline (up to 15
        # minutes to followup.send after), independent of how slow add_roles turns out to be.
        #
        # thinking=True matters here and is easy to miss: for a component (button) interaction,
        # discord.py's defer() silently drops `ephemeral` unless `thinking=True` is also passed --
        # without it, the ack is a "deferred_message_update" (edit the original message in place),
        # which this code never fulfills (it only ever calls followup.send, never
        # edit_original_response). Discord's client then shows "This interaction failed" even
        # though a followup message did go out, because the implied "I'll edit this message"
        # contract was never kept. thinking=True switches the ack to "I'm sending a new ephemeral
        # message", which followup.send actually fulfills.
        await interaction.response.defer(ephemeral=True, thinking=True)

        role = (
            interaction.guild.get_role(self.community_role_id)
            if self.community_role_id and interaction.guild else None
        )
        already_has_role = bool(role and role in interaction.user.roles)
        outcome = agree_outcome(role is not None, already_has_role)

        if outcome == "no_role_configured":
            await interaction.followup.send(
                "The community role isn't configured yet — let an admin know.", ephemeral=True,
            )
            return
        if outcome == "already_member":
            await interaction.followup.send("You already have access. ✅", ephemeral=True)
            return
        try:
            await interaction.user.add_roles(role, reason="Agreed to community rules")
            await interaction.followup.send(
                "✅ Welcome! You now have access to the community.", ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.followup.send(
                "I couldn't grant the role — missing permission. Let an admin know.", ephemeral=True,
            )
        except Exception as e:
            # Last-resort net: whatever else goes wrong, the member still gets SOME feedback
            # instead of the silent timeout this whole fix is about.
            print(f"[rules] unexpected error granting community role: {e}")
            await interaction.followup.send(
                "Something went wrong granting the role — let an admin know.", ephemeral=True,
            )
