"""The rules-agreement gate: react with an emoji on a posted embed (English first, then Latvian)
to get the community role -- added 2026-12-08, per your request, REPLACING the "I Agree" button
version from earlier the same day. Switched from a button to a reaction because button clicks are
Discord *interactions*, which must be acknowledged within a hard 3-second deadline or the click
shows a (sometimes misleading) failure to the member -- two separate bugs in that deadline's
handling were found and fixed in production and the exact same symptom still recurred, which
pointed at something more fundamental than either fix addressed. A raw reaction add
(`on_raw_reaction_add`) is a plain gateway event with no acknowledgment deadline at all: there is
nothing to time out, nothing to defer, and nothing that can show the member a transient failure
for something that actually worked.

Shared by both `invite_tracker.py` (the live gateway client `signal_bot.py` actually runs) and
`bot/client.py` (the new, not-yet-cut-over pipeline) so the wording and the grant logic can't
drift between the two -- each file only wires its own `on_ready`/`setup_hook` (fetching its own
configured channel, loading its own state file, registering its own `on_raw_reaction_add`).

The embed content below is a DRAFT template, not your exact wording -- you asked for a generic
starting point to edit, not for your server's real rules. Review and adjust the numbered rules
(and the Latvian translation) before this goes live for real.
"""
from __future__ import annotations

import json
import os

RULES_AGREE_EMOJI = "✅"


def agree_outcome(role_exists: bool, already_has_role: bool) -> str:
    """One of "no_role_configured", "already_member", "granted" -- the three outcomes a reaction
    can lead to. Pulled out so it's testable without any live discord objects."""
    if not role_exists:
        return "no_role_configured"
    if already_has_role:
        return "already_member"
    return "granted"


def is_agree_reaction(message_id: int, rules_message_id: int | None, emoji: str, is_bot: bool) -> bool:
    """True if a raw reaction-add event is a real agreement: on the rules message specifically
    (not some other message the bot happens to be in), the right emoji, from a real member --
    never the bot's own reaction on the message (added once, at post time, as the one-tap target)."""
    if is_bot or rules_message_id is None or message_id != rules_message_id:
        return False
    return emoji == RULES_AGREE_EMOJI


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
            "React with ✅ below to confirm you've read this and get access."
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
            "Reaģējiet ar ✅ zemāk, lai apstiprinātu, ka esat izlasījis šo, un "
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
