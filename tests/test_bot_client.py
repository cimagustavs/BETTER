import asyncio
import os
from datetime import datetime, timedelta, timezone

from db.models import Fixture, Pick, Settlement
from bot.client import _unposted_picks, build_bot, ensure_rules_posted, post_due_picks, post_weekly_recap
from bot.rules import RULES_AGREE_EMOJI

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
        self.reactions_added = []

    async def add_reaction(self, emoji):
        self.reactions_added.append(emoji)


class _FakeChannel:
    def __init__(self):
        self.sent = []
        self.sent_kwargs = []
        self.sent_messages = []
        self._next_id = 1000

    async def send(self, *, embed=None, embeds=None, **kwargs):
        self.sent.append(embed if embed is not None else embeds)
        self.sent_kwargs.append(kwargs)
        self._next_id += 1
        message = _FakeMessage(self._next_id)
        self.sent_messages.append(message)
        return message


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
    assert bot.intents.reactions is True


def test_ensure_rules_posted_sends_both_embeds_and_marks_posted(tmp_path, monkeypatch):
    monkeypatch.setattr("bot.client.RULES_CHANNEL_ID", "789")
    monkeypatch.setattr("bot.client.RULES_STATE_PATH", str(tmp_path / "rules_state.json"))
    channel = _FakeChannel()
    bot = _FakeBot(channel)

    posted = asyncio.run(ensure_rules_posted(bot))

    assert posted is True
    assert len(channel.sent) == 1
    assert len(channel.sent[0]) == 2  # English embed, then Latvian
    assert "view" not in channel.sent_kwargs[0]
    assert channel.sent_messages[0].reactions_added == [RULES_AGREE_EMOJI]
    # a second call must not re-post -- rules_state.json now says "posted" + "mechanism": "reaction"
    posted2 = asyncio.run(ensure_rules_posted(bot))
    assert posted2 is False
    assert len(channel.sent) == 1


def test_ensure_rules_posted_reposts_once_over_old_button_era_state(tmp_path, monkeypatch):
    # Old state from the button-era gate has "posted": True but no "mechanism" -- the first run
    # after the reaction pivot must treat that as "not yet posted with the new mechanism" and
    # post a fresh reaction-based message rather than skipping forever.
    from bot.rules import save_rules_state

    state_path = str(tmp_path / "rules_state.json")
    save_rules_state({"posted": True, "channel_id": "789", "message_id": 1}, state_path)
    monkeypatch.setattr("bot.client.RULES_CHANNEL_ID", "789")
    monkeypatch.setattr("bot.client.RULES_STATE_PATH", state_path)
    channel = _FakeChannel()

    posted = asyncio.run(ensure_rules_posted(_FakeBot(channel)))

    assert posted is True
    assert len(channel.sent) == 1


def test_ensure_rules_posted_is_a_noop_without_a_configured_channel(tmp_path, monkeypatch):
    monkeypatch.setattr("bot.client.RULES_CHANNEL_ID", None)
    monkeypatch.setattr("bot.client.RULES_STATE_PATH", str(tmp_path / "rules_state.json"))

    posted = asyncio.run(ensure_rules_posted(_FakeBot(_FakeChannel())))

    assert posted is False


def test_ensure_rules_posted_is_a_noop_when_the_channel_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr("bot.client.RULES_CHANNEL_ID", "789")
    monkeypatch.setattr("bot.client.RULES_STATE_PATH", str(tmp_path / "rules_state.json"))

    posted = asyncio.run(ensure_rules_posted(_FakeBot(None)))

    assert posted is False
