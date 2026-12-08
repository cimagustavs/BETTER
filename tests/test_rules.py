from bot.rules import RULES_BUTTON_CUSTOM_ID, agree_outcome, build_rules_embeds, load_rules_state, save_rules_state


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
