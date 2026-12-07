import json

from bot.invites import (
    InviteSnapshot,
    find_new_inviter,
    load_state,
    record_join,
    record_leave,
    refreshed_cache,
    reward_earned,
    save_state,
)


def test_load_state_defaults_when_file_is_missing(tmp_path):
    state = load_state(str(tmp_path / "nope.json"))
    assert state == {"counts": {}, "invitees": {}}


def test_load_state_wraps_an_old_flat_counts_dict_for_back_compat(tmp_path):
    path = tmp_path / "invites.json"
    path.write_text(json.dumps({"111": 3, "222": 1}))
    state = load_state(str(path))
    assert state["counts"] == {"111": 3, "222": 1}
    assert state["invitees"] == {}


def test_save_and_load_round_trips(tmp_path):
    path = str(tmp_path / "sub" / "invites.json")
    state = {"counts": {"1": 2}, "invitees": {"99": "1"}}
    save_state(state, path)
    assert load_state(path) == state


def test_find_new_inviter_detects_the_invite_whose_uses_increased():
    cache = {"abc": 3, "xyz": 10}
    current = [
        InviteSnapshot(code="abc", uses=4, inviter_id=111),
        InviteSnapshot(code="xyz", uses=10, inviter_id=222),
    ]
    assert find_new_inviter(cache, current) == 111


def test_find_new_inviter_returns_none_when_nothing_changed():
    cache = {"abc": 3}
    current = [InviteSnapshot(code="abc", uses=3, inviter_id=111)]
    assert find_new_inviter(cache, current) is None


def test_find_new_inviter_returns_none_when_a_brand_new_invite_code_has_a_bot_inviter():
    cache = {}
    current = [InviteSnapshot(code="new", uses=1, inviter_id=999, inviter_is_bot=True)]
    assert find_new_inviter(cache, current) is None


def test_find_new_inviter_treats_an_unseen_code_as_an_increase_from_zero():
    cache = {}
    current = [InviteSnapshot(code="new", uses=1, inviter_id=555)]
    assert find_new_inviter(cache, current) == 555


def test_refreshed_cache_maps_code_to_uses():
    current = [InviteSnapshot(code="a", uses=2, inviter_id=1), InviteSnapshot(code="b", uses=5, inviter_id=2)]
    assert refreshed_cache(current) == {"a": 2, "b": 5}


def test_record_join_increments_count_and_tracks_the_invitee():
    state = {"counts": {}, "invitees": {}}
    count1 = record_join(state, inviter_id=111, member_id=1)
    count2 = record_join(state, inviter_id=111, member_id=2)
    assert count1 == 1
    assert count2 == 2
    assert state["invitees"] == {"1": "111", "2": "111"}


def test_record_leave_decrements_and_returns_inviter_and_new_count():
    state = {"counts": {"111": 2}, "invitees": {"1": "111"}}
    result = record_leave(state, member_id=1)
    assert result == (111, 1)
    assert state["counts"]["111"] == 1
    assert "1" not in state["invitees"]


def test_record_leave_floors_at_zero():
    state = {"counts": {"111": 0}, "invitees": {"1": "111"}}
    result = record_leave(state, member_id=1)
    assert result == (111, 0)


def test_record_leave_returns_none_for_an_unattributed_member():
    state = {"counts": {}, "invitees": {}}
    assert record_leave(state, member_id=42) is None


def test_reward_earned_uses_threshold():
    assert reward_earned(5, threshold=5) is True
    assert reward_earned(4, threshold=5) is False
