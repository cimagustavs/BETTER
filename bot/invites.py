"""Pure invite-attribution logic, ported from the top-level `invite_tracker.py`'s event-handler
closures into standalone functions `bot/client.py` wires to real discord.py events on the merged
Bot. The behavior is unchanged from `invite_tracker.py` (same diff-the-invite-use-counts
attribution, same retained-invite accounting, same reward-at-threshold rule) -- only the glue
moved, so this can be unit tested without a live gateway connection, which `invite_tracker.py`
itself never had.

State shape (unchanged from invite_tracker.py, same JSON file so an existing deploy's
invites.json keeps working): {"counts": {inviter_id_str: retained_count},
"invitees": {invitee_id_str: inviter_id_str}}.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass

DEFAULT_INVITE_THRESHOLD = 5


def load_state(path: str) -> dict:
    try:
        with open(path) as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        data = {}
    # Back-compat: older deploys persisted a flat {inviter_id: count} dict at the top level.
    if "counts" not in data:
        data = {"counts": data}
    data.setdefault("counts", {})
    data.setdefault("invitees", {})
    return data


def save_state(state: dict, path: str) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, path)


@dataclass(frozen=True)
class InviteSnapshot:
    code: str
    uses: int
    inviter_id: int | None
    inviter_is_bot: bool = False


def refreshed_cache(current: list[InviteSnapshot]) -> dict[str, int]:
    return {inv.code: inv.uses for inv in current}


def find_new_inviter(cache: dict[str, int], current: list[InviteSnapshot]) -> int | None:
    """Which invite's use-count went up since the last snapshot (`cache`) -- None if none did, or
    if the responsible invite's own inviter is itself a bot. Mirrors invite_tracker.py's exact
    guard ("if inviter is None or inviter.bot: return"), just split out of the event handler."""
    inviter_id = None
    inviter_is_bot = False
    for inv in current:
        prev = cache.get(inv.code, 0)
        if inv.uses > prev:
            inviter_id = inv.inviter_id
            inviter_is_bot = inv.inviter_is_bot
    if inviter_id is None or inviter_is_bot:
        return None
    return inviter_id


def record_join(state: dict, inviter_id: int, member_id: int) -> int:
    """Credits `inviter_id` with one retained invite for `member_id`, mutating `state` in place.
    Returns the inviter's new count."""
    key = str(inviter_id)
    state["counts"][key] = state["counts"].get(key, 0) + 1
    state["invitees"][str(member_id)] = key
    return state["counts"][key]


def record_leave(state: dict, member_id: int) -> tuple[int, int] | None:
    """Decrements the credited inviter's retained count for `member_id`, mutating `state` in
    place. None if this member was never attributed to an inviter (joined before tracking
    started, or the join couldn't be attributed). Returns (inviter_id, new_count) otherwise --
    the count is floored at 0, same as invite_tracker.py's own `max(0, ...)`."""
    inviter_key = state["invitees"].pop(str(member_id), None)
    if inviter_key is None:
        return None
    new_count = max(0, state["counts"].get(inviter_key, 0) - 1)
    state["counts"][inviter_key] = new_count
    return int(inviter_key), new_count


def reward_earned(count: int, threshold: int = DEFAULT_INVITE_THRESHOLD) -> bool:
    return count >= threshold
