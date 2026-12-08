from bot.rules import (
    RULES_AGREE_EMOJI, agree_outcome, build_rules_embeds, is_agree_reaction, load_rules_state,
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


def test_load_rules_state_defaults_when_file_is_missing(tmp_path):
    assert load_rules_state(str(tmp_path / "nope.json")) == {}


def test_save_and_load_rules_state_round_trips(tmp_path):
    path = str(tmp_path / "sub" / "rules_state.json")
    state = {"posted": True, "mechanism": "reaction", "channel_id": "123", "message_id": 456}
    save_rules_state(state, path)
    assert load_rules_state(path) == state


def test_load_rules_state_defaults_on_corrupt_json(tmp_path):
    path = tmp_path / "rules_state.json"
    path.write_text("not json")
    assert load_rules_state(str(path)) == {}


def test_is_agree_reaction_true_for_the_right_message_and_emoji():
    assert is_agree_reaction(
        message_id=1, rules_message_id=1, emoji=RULES_AGREE_EMOJI, is_bot=False,
    ) is True


def test_is_agree_reaction_false_for_a_different_message():
    # Some other message the bot happens to be in -- never treated as agreement.
    assert is_agree_reaction(
        message_id=2, rules_message_id=1, emoji=RULES_AGREE_EMOJI, is_bot=False,
    ) is False


def test_is_agree_reaction_false_for_a_different_emoji():
    assert is_agree_reaction(
        message_id=1, rules_message_id=1, emoji="👍", is_bot=False,
    ) is False


def test_is_agree_reaction_false_for_the_bots_own_reaction():
    # The bot adds RULES_AGREE_EMOJI itself at post time, as the one-tap target -- that add
    # fires on_raw_reaction_add too, and must never be treated as a real agreement.
    assert is_agree_reaction(
        message_id=1, rules_message_id=1, emoji=RULES_AGREE_EMOJI, is_bot=True,
    ) is False


def test_is_agree_reaction_false_when_no_rules_message_is_tracked_yet():
    assert is_agree_reaction(
        message_id=1, rules_message_id=None, emoji=RULES_AGREE_EMOJI, is_bot=False,
    ) is False
