from bot.channel_access import access_plan, parse_channel_ids


def test_parse_channel_ids_splits_and_converts_to_int():
    assert parse_channel_ids("111,222,333") == [111, 222, 333]


def test_parse_channel_ids_is_empty_for_none_or_empty_string():
    assert parse_channel_ids(None) == []
    assert parse_channel_ids("") == []


def test_parse_channel_ids_skips_blank_pieces():
    assert parse_channel_ids("111,,222,") == [111, 222]


def test_access_plan_allows_everyone_on_free_channels():
    plan = access_plan([111], [])
    assert plan == [(111, "default_role", True)]


def test_access_plan_denies_everyone_and_allows_silver_on_silver_channels():
    plan = access_plan([], [222])
    assert plan == [(222, "default_role", False), (222, "silver_role", True)]


def test_access_plan_combines_free_and_silver_channels_independently():
    plan = access_plan([111], [222])
    assert plan == [
        (111, "default_role", True),
        (222, "default_role", False),
        (222, "silver_role", True),
    ]


def test_access_plan_is_empty_when_no_channels_configured():
    assert access_plan([], []) == []


def test_access_plan_treats_a_channel_in_both_lists_as_silver_only():
    # last write wins: free's "allow everyone" is applied first, then silver's "deny everyone"
    # overrides it -- bot/client.py applies the plan in order, so the end state is silver-only.
    plan = access_plan([999], [999])
    assert plan == [
        (999, "default_role", True),
        (999, "default_role", False),
        (999, "silver_role", True),
    ]
