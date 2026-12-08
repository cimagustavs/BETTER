import asyncio

import discord

from bot.rules import (
    RULES_BUTTON_CUSTOM_ID, RulesAgreeView, agree_outcome, build_rules_embeds, load_rules_state,
    save_rules_state,
)


def test_agree_outcome_no_role_configured():
    assert agree_outcome(role_exists=False, already_has_role=False) == "no_role_configured"


def test_agree_outcome_already_member():
    assert agree_outcome(role_exists=True, already_has_role=True) == "already_member"


def test_agree_outcome_granted():
    assert agree_outcome(role_exists=True, already_has_role=False) == "granted"


def test_build_rules_embeds_is_english_first_then_latvian():
    english, latvian = build_rules_embeds()
    assert "Rules" in english["title"]
    assert "noteikumi" in latvian["title"].lower()


def test_build_rules_embeds_button_custom_id_is_stable():
    # Not built into the embeds themselves (it's on the View), but the two must agree so a
    # restart's re-registered view still matches the button on an already-posted message.
    assert RULES_BUTTON_CUSTOM_ID == "rules_agree_button"


def test_load_rules_state_defaults_when_file_is_missing(tmp_path):
    assert load_rules_state(str(tmp_path / "nope.json")) == {}


def test_save_and_load_rules_state_round_trips(tmp_path):
    path = str(tmp_path / "sub" / "rules_state.json")
    state = {"posted": True, "channel_id": "123", "message_id": 456}
    save_rules_state(state, path)
    assert load_rules_state(path) == state


def test_load_rules_state_defaults_on_corrupt_json(tmp_path):
    path = tmp_path / "rules_state.json"
    path.write_text("not json")
    assert load_rules_state(str(path)) == {}


class _FakeRole:
    def __init__(self, role_id):
        self.id = role_id


class _FakeGuild:
    def __init__(self, roles_by_id):
        self._roles_by_id = roles_by_id

    def get_role(self, role_id):
        return self._roles_by_id.get(role_id)


class _FakeUser:
    def __init__(self, roles=None, add_roles_raises=None):
        self.roles = roles or []
        self.added = []
        self._add_roles_raises = add_roles_raises

    async def add_roles(self, role, reason=None):
        if self._add_roles_raises:
            raise self._add_roles_raises
        self.added.append((role.id, reason))
        self.roles.append(role)


class _FakeResponse:
    def __init__(self):
        self.deferred = False
        self.defer_kwargs = None

    async def defer(self, ephemeral=False, thinking=False):
        self.deferred = True
        self.defer_kwargs = {"ephemeral": ephemeral, "thinking": thinking}


class _FakeFollowup:
    def __init__(self):
        self.sent = []

    async def send(self, content, ephemeral=False):
        self.sent.append(content)


class _FakeInteraction:
    def __init__(self, guild, user):
        self.guild = guild
        self.user = user
        self.response = _FakeResponse()
        self.followup = _FakeFollowup()


def _click(interaction, community_role_id=42):
    """Invokes the real decorated button callback the same way discord.py's own dispatch does --
    `view.children[0].callback(interaction)` -- so this exercises the actual glue code, not just
    the pure agree_outcome() helper it calls into."""
    view = RulesAgreeView(community_role_id)
    return view.children[0].callback(interaction)


def test_agree_defers_before_the_slow_add_roles_call():
    # The bug this guards against: acking only AFTER add_roles finishes means any slip past
    # Discord's 3-second interaction deadline times the click out with zero feedback.
    interaction = _FakeInteraction(_FakeGuild({42: _FakeRole(42)}), _FakeUser())
    asyncio.run(_click(interaction))
    assert interaction.response.deferred is True


def test_agree_defers_with_thinking_true_not_just_ephemeral():
    # The second bug this guards against: for a component (button) interaction, discord.py's
    # defer() silently drops `ephemeral` unless `thinking=True` is also passed -- without it, the
    # ack is a "deferred_message_update" (edit the original message), which this code never
    # fulfills, and Discord shows "This interaction failed" even though a followup did go out.
    interaction = _FakeInteraction(_FakeGuild({42: _FakeRole(42)}), _FakeUser())
    asyncio.run(_click(interaction))
    assert interaction.response.defer_kwargs == {"ephemeral": True, "thinking": True}


def test_agree_grants_the_role_and_sends_a_followup():
    user = _FakeUser()
    interaction = _FakeInteraction(_FakeGuild({42: _FakeRole(42)}), user)
    asyncio.run(_click(interaction))
    assert user.added == [(42, "Agreed to community rules")]
    assert interaction.followup.sent == ["✅ Welcome! You now have access to the community."]


def test_agree_tells_an_existing_member_they_already_have_access():
    role = _FakeRole(42)
    user = _FakeUser(roles=[role])
    interaction = _FakeInteraction(_FakeGuild({42: role}), user)
    asyncio.run(_click(interaction))
    assert user.added == []
    assert interaction.followup.sent == ["You already have access. ✅"]


def test_agree_tells_the_clicker_when_no_role_is_configured():
    interaction = _FakeInteraction(_FakeGuild({}), _FakeUser())
    asyncio.run(_click(interaction, community_role_id=None))
    assert interaction.followup.sent == ["The community role isn't configured yet — let an admin know."]


class _FakeHTTPResponse:
    status = 403
    reason = "Forbidden"


def test_agree_reports_missing_permission_without_crashing():
    forbidden = discord.Forbidden(response=_FakeHTTPResponse(), message="missing perms")
    user = _FakeUser(add_roles_raises=forbidden)
    interaction = _FakeInteraction(_FakeGuild({42: _FakeRole(42)}), user)
    asyncio.run(_click(interaction))
    assert "missing permission" in interaction.followup.sent[0].lower()


def test_agree_still_responds_on_an_unexpected_error():
    user = _FakeUser(add_roles_raises=RuntimeError("boom"))
    interaction = _FakeInteraction(_FakeGuild({42: _FakeRole(42)}), user)
    asyncio.run(_click(interaction))
    assert "something went wrong" in interaction.followup.sent[0].lower()
