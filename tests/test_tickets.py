from bot.tickets import is_ticket_channel, price_usd, ticket_channel_name


def test_ticket_channel_name_is_deterministic_per_buyer():
    assert ticket_channel_name(12345) == "ticket-12345"
    assert ticket_channel_name(12345) == ticket_channel_name(12345)


def test_is_ticket_channel_matches_only_the_naming_convention():
    assert is_ticket_channel("ticket-12345")
    assert not is_ticket_channel("general")
    assert not is_ticket_channel("tickets-archive")  # no trailing "s" -- must match the exact prefix


def test_price_usd_monthly_and_yearly():
    assert price_usd("monthly") == 30
    assert price_usd("yearly") == 250
