import asyncio
import os
from datetime import datetime, timedelta, timezone

from db.models import Fixture, Pick, Settlement
from bot.client import _unposted_picks, build_bot, post_due_picks, post_weekly_recap

SPORT = "football"
KICKOFF = datetime(2026, 1, 10, 15, 0, tzinfo=timezone.utc)


def _fixture(db, event_id="fd-1", home="Arsenal", away="Chelsea"):
    fixture = Fixture(
        sport=SPORT, source="football_data", source_event_id=event_id,
        competition_code="PL", competition_name="Premier League",
        home_name=home, away_name=away, kickoff_utc=KICKOFF, status="SCHEDULED",
    )
    db.add(fixture)
    db.flush()
    return fixture


def _pick(db, event_id="fd-1", market="home_win", discord_message_id=None):
    pick = Pick(
        sport=SPORT, event_id=event_id, market=market, model_prob=0.55, book_price=2.0,
        book_name="pinnacle", edge=0.05, kelly_stake=0.02, tier="silver",
        discord_message_id=discord_message_id,
    )
    db.add(pick)
    db.flush()
    return pick


class _FakeMessage:
    def __init__(self, message_id):
        self.id = message_id


class _FakeChannel:
    def __init__(self):
        self.sent = []
        self.sent_kwargs = []
        self._next_id = 1000

    async def send(self, *, embed, **kwargs):
        self.sent.append(embed)
        self.sent_kwargs.append(kwargs)
        self._next_id += 1
        return _FakeMessage(self._next_id)


class _FakeBot:
    def __init__(self, channel):
        self._channel = channel

    def get_channel(self, channel_id):
        return self._channel


def test_unposted_picks_excludes_already_posted(db):
    _fixture(db)
    _pick(db, market="home_win", discord_message_id=None)
    _pick(db, market="draw", discord_message_id="12345")

    rows = _unposted_picks(db)

    assert len(rows) == 1
    assert rows[0][0].market == "home_win"


def test_post_due_picks_sends_an_embed_and_marks_the_pick_posted(db, monkeypatch):
    monkeypatch.setattr("bot.client.PICKS_CHANNEL_ID", "123")
    _fixture(db)
    pick = _pick(db, market="home_win")
    channel = _FakeChannel()
    bot = _FakeBot(channel)

    n = asyncio.run(post_due_picks(bot, db))

    assert n == 1
    assert len(channel.sent) == 1
    db.refresh(pick)
    assert pick.discord_message_id is not None
    # a second tick must not re-post -- discord_message_id is now set
    n2 = asyncio.run(post_due_picks(bot, db))
    assert n2 == 0
    assert len(channel.sent) == 1


def test_post_due_picks_is_a_noop_without_a_configured_channel(db, monkeypatch):
    monkeypatch.setattr("bot.client.PICKS_CHANNEL_ID", None)
    _fixture(db)
    _pick(db)

    n = asyncio.run(post_due_picks(_FakeBot(_FakeChannel()), db))

    assert n == 0


def test_post_due_picks_is_a_noop_when_the_channel_is_not_cached(db, monkeypatch):
    monkeypatch.setattr("bot.client.PICKS_CHANNEL_ID", "123")
    _fixture(db)
    _pick(db)

    n = asyncio.run(post_due_picks(_FakeBot(None), db))

    assert n == 0


def test_post_weekly_recap_sends_an_embed_with_a_chart_file(db, monkeypatch):
    monkeypatch.setattr("bot.client.RECAP_CHANNEL_ID", "456")
    _fixture(db)
    pick = _pick(db, market="home_win")
    db.add(Settlement(
        pick_id=pick.id, hit=True, profit_units=1.0,
        settled_at=datetime.now(timezone.utc) - timedelta(days=1),
    ))
    db.flush()
    channel = _FakeChannel()

    posted = asyncio.run(post_weekly_recap(_FakeBot(channel), db))

    assert posted is True
    assert len(channel.sent) == 1
    assert "file" in channel.sent_kwargs[0]
    discord_file = channel.sent_kwargs[0]["file"]
    assert discord_file.filename == "recap.png"


def test_post_weekly_recap_is_a_noop_without_a_configured_channel(db, monkeypatch):
    monkeypatch.setattr("bot.client.RECAP_CHANNEL_ID", None)
    posted = asyncio.run(post_weekly_recap(_FakeBot(_FakeChannel()), db))
    assert posted is False


def test_post_weekly_recap_is_a_noop_when_the_channel_is_not_cached(db, monkeypatch):
    monkeypatch.setattr("bot.client.RECAP_CHANNEL_ID", "456")
    posted = asyncio.run(post_weekly_recap(_FakeBot(None), db))
    assert posted is False


def test_post_weekly_recap_cleans_up_its_temp_chart_file(db, monkeypatch):
    monkeypatch.setattr("bot.client.RECAP_CHANNEL_ID", "456")
    channel = _FakeChannel()
    asyncio.run(post_weekly_recap(_FakeBot(channel), db))
    chart_path = channel.sent_kwargs[0]["file"].fp.name
    assert not os.path.exists(chart_path)


def test_build_bot_constructs_without_connecting():
    # GUILD_ID/INVITE_REWARD_ROLE_ID are read once at import time (see bot/client.py) and are
    # already unset in this test environment -- build_bot() must still construct cleanly rather
    # than requiring Discord config just to build the object.
    bot = build_bot()
    assert bot.intents.guilds is True
    assert bot.intents.members is True


class _FakeRole:
    def __init__(self, role_id):
        self.id = role_id
        self.name = f"role-{role_id}"


class _FakeGuild:
    def __init__(self, guild_id, roles_by_id=None):
        self.id = guild_id
        self._roles_by_id = roles_by_id or {}

    def get_role(self, role_id):
        return self._roles_by_id.get(role_id)

    async def invites(self):
        return []  # no invites configured -- on_member_join's invite-attribution bails out early

    def get_channel(self, channel_id):
        return None


class _FakeMember:
    def __init__(self, guild, is_bot=False):
        self.guild = guild
        self.bot = is_bot
        self.roles = []
        self.added = []

    async def add_roles(self, role, reason=None):
        self.added.append((role.id, reason))
        self.roles.append(role)


async def _dispatch_member_join(bot, member):
    """discord.py's `Bot.dispatch` schedules the registered listener as a task on `bot.loop`,
    which only exists once async setup has run -- not a plain function call, so every test that
    exercises an `on_member_join`/`on_member_remove` closure needs this same little dance."""
    await bot._async_setup_hook()
    bot.invite_cache = {}
    bot.invite_state = {"counts": {}, "invitees": {}}
    bot.dispatch("member_join", member)
    await asyncio.sleep(0.05)


def test_on_member_join_grants_the_community_autorole(monkeypatch):
    monkeypatch.setattr("bot.client.GUILD_ID", 1)
    monkeypatch.setattr("bot.client.COMMUNITY_ROLE_ID", 42)
    monkeypatch.setattr("bot.client.INVITE_REWARD_ROLE_ID", None)
    bot = build_bot()
    guild = _FakeGuild(1, roles_by_id={42: _FakeRole(42)})
    member = _FakeMember(guild)

    asyncio.run(_dispatch_member_join(bot, member))

    assert member.added == [(42, "Community autorole on join")]


def test_on_member_join_is_a_noop_without_a_configured_community_role(monkeypatch):
    monkeypatch.setattr("bot.client.GUILD_ID", 1)
    monkeypatch.setattr("bot.client.COMMUNITY_ROLE_ID", None)
    monkeypatch.setattr("bot.client.INVITE_REWARD_ROLE_ID", None)
    bot = build_bot()
    guild = _FakeGuild(1)
    member = _FakeMember(guild)

    asyncio.run(_dispatch_member_join(bot, member))

    assert member.added == []


def test_on_member_join_skips_bots_entirely_no_autorole_granted(monkeypatch):
    monkeypatch.setattr("bot.client.GUILD_ID", 1)
    monkeypatch.setattr("bot.client.COMMUNITY_ROLE_ID", 42)
    monkeypatch.setattr("bot.client.INVITE_REWARD_ROLE_ID", None)
    bot = build_bot()
    guild = _FakeGuild(1, roles_by_id={42: _FakeRole(42)})
    member = _FakeMember(guild, is_bot=True)

    asyncio.run(_dispatch_member_join(bot, member))

    assert member.added == []
