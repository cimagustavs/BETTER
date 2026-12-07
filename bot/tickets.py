"""Gold VIP ticket flow: pure, Discord/DB-free helpers for `/buy_vip` and `/admin grant_vip` /
`/admin close_ticket` (bot/commands/tickets.py, bot/commands/admin.py) -- channel naming, price
lookup, and the ticket-channel marker, kept separate from the actual discord.py API calls so
they're trivially unit-testable (mirrors bot/invites.py's split for the same reason).

Payment verification itself is entirely manual: this module, and the commands built on it, never
touch a blockchain. An admin checks the Solana wallet themselves and runs `/admin grant_vip` once
the transfer has cleared -- there is no automated on-chain confirmation here.
"""
from __future__ import annotations

PRICE_USD = {"monthly": 30, "yearly": 250}
PLAN_LABEL = {"monthly": "Monthly", "yearly": "Yearly"}
TICKET_PREFIX = "ticket-"


def ticket_channel_name(user_id: int) -> str:
    """Deterministic per-buyer channel name -- lets `/buy_vip` detect an already-open ticket
    instead of creating a duplicate."""
    return f"{TICKET_PREFIX}{user_id}"


def is_ticket_channel(channel_name: str) -> bool:
    return channel_name.startswith(TICKET_PREFIX)


def price_usd(plan: str) -> int:
    return PRICE_USD[plan]
