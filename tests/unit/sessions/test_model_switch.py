"""Switching a live session's model from the Chat view's model chip: the
command each agent gets, and Claude Code's "Switch model?" dialog read off the
screen. The screens are the probed ones (Claude Code 2.1.322 and, for the
picker, 2.1.323), verbatim."""

from __future__ import annotations

import pytest

from src.session_view.conversation import model_switch as ms

# Claude Code's dialog after `/model opus` in a conversation with history.
DIALOG = [
    "❯ reply with just the word ok",
    "● ok",
    "✻ Sautéed for 2s · done 9:45 PM",
    "❯ /model opus",
    "─" * 60,
    "  Switch model?",
    "  Your next response will be slower and use more tokens",
    "  This conversation is cached for the current model. Switching to Opus 5.5 means the full history gets re-read.",
    "  ❯ 1. Yes, switch to Opus 5.5",
    "    2. No, go back",
]

# Claude Code's bare `/model` picker, on Sonnet: the session-only switch is
# its `s` key, Enter saves the default.
PICKER = [
    "❯ /model",
    "─" * 60,
    "  Select model",
    "  Switch between Claude models. Your pick becomes the default for new sessions. "
    "For other/previous model names,",
    "  specify with --model.",
    "    1.  Default (recommended)  Opus 5.5 · Best for everyday, complex tasks",
    "    2.  Opus 5.5               For complex work and everyday tasks",
    "    3.  Fable 5.2              For your toughest challenges",
    "  ❯ 4.  Sonnet 5.5 ✔           Most efficient for simpler tasks",
    "    5.  Haiku 5.5              Fastest for quick answers",
    "    ▸   More models",
    "  ◐ Medium effort (default) ←/→ to adjust",
    "  Enter to set as default · s to use this session only · Esc to cancel",
]

# The picker as Claude Code 2.1.325 paints it on a 56-column phone terminal,
# captured from a throwaway session: the footer wraps, so "s to use this
# session only" is split across two lines.
PICKER_NARROW = [
    "❯ /model",
    "▔" * 56,
    "   Select model",
    "   Switch between Claude models. Your pick becomes",
    "   the default for new sessions. For other/previous",
    "   model names, specify with --model.",
    "   ❯ 1.  Default (recommended) ✔  Opus 5.5 · Best for",
    "                                  everyday, complex",
    "                                  tasks",
    "     2.  Opus 5.5                 For complex work",
    "                                  and everyday tasks",
    "     3.  Fable 5.2                For your toughest",
    "                                  challenges",
    "     4.  Sonnet 5.5               Most efficient for",
    "                                  simpler tasks",
    "     5.  Haiku 5.5                Fastest for quick",
    "                                  answers",
    "     ▸   More models",
    "   ◐ Medium effort (default) ←/→ to adjust",
    "   Enter to set as default · s to use this session",
    "   only · Esc to cancel",
]

# The same picker at full width in 2.1.325: rows carry the short family name.
PICKER_WIDE = [
    "❯ /model",
    "─" * 60,
    "  Select model",
    "  Switch between Claude models. Your pick becomes the default for new sessions. For other/previous model names,",
    "  specify with --model.",
    "  ❯ 1. Default (recommended) ✔  Opus 5.5 · Best for everyday, complex tasks",
    "    2. Opus                     Opus 5.5 · Best for everyday, complex tasks",
    "    3. Fable                    Fable 5.2 · Most capable for your hardest and longest-running tasks",
    "    4. Sonnet                   Sonnet 5.5 · Efficient for routine tasks",
    "    5. Haiku                    Haiku 5.5 · Fastest for quick answers",
    "  ◐ Medium effort (default) ←/→ to adjust",
    "  Enter to set as default · s to use this session only · Esc to cancel",
]

# 2.1.337 reworded the footer: it no longer opens with "Enter to", and a phone
# width drops the navigation words too.
PICKER_337 = PICKER[:-1] + [
    "  ↑/↓ to navigate · s to use this session only · Enter to save · Esc to cancel",
]
PICKER_337_NARROW = PICKER_NARROW[:-2] + [
    "  s to use this session only · Enter to save · Esc to",
    "  cancel",
]

# 2.1.353 writes the footer in lower case (captured from a throwaway session).
PICKER_353 = [
    "❯ /model",
    "─" * 100,
    "  Select model",
    "  Your pick is the default for new sessions. For other models, use --model.",
    "    1.  Default (recommended)  Opus 5.5 · For complex work and everyday tasks",
    "  ❯ 2.  Opus 5.5 ✔             For complex work and everyday tasks",
    "    3.  Fable 5.2              For your toughest challenges",
    "    4.  Sonnet 5.5             Most efficient for simpler tasks",
    "    5.  Haiku 5.5              Fastest for quick answers",
    "    ▸   More models",
    "  ◐ Medium effort (default) ←/→ to adjust",
    "  ↑/↓ to navigate · s to use this session only · enter to save · esc to cancel",
]
# The wrapped phone-width footer, in the same lower case.
PICKER_353_NARROW = [line.replace("✔", "✓") for line in PICKER_NARROW[:-2]] + [
    "  s to use this session only · enter to save · esc to",
    "  cancel",
]

# 2.1.354, the first build listing Opus 5.6 and Sonnet 5.6 (captured from a
# throwaway session).
PICKER_354 = [
    "❯ /model",
    "─" * 120,
    "  Select model",
    "  Your pick is the default for new sessions. For other models, use --model.",
    "    1.  Default (recommended)  Opus 5.6 · For complex work and everyday tasks",
    "  ❯ 2.  Opus 5.6 ✔             For complex work and everyday tasks",
    "    3.  Fable 5.2              For your toughest challenges",
    "    4.  Sonnet 5.6             Most efficient for simpler tasks",
    "    5.  Haiku 5.5              Fastest for quick answers",
    "    ▸   More models",
    "  ◐ Medium effort (default) ←/→ to adjust",
    "  ↑/↓ to navigate · s to use this session only · enter to save · esc to cancel",
]

# The same terminal once the switch went in: the dialog is gone.
AFTER = [
    "❯ /model",
    "  ⎿  Set model to Opus 5.5 for this session only",
    "─" * 60,
    "❯",
]


@pytest.mark.parametrize("agent,value,command,label", [
    # Claude's bare /model opens the picker; /model <id> would save the default.
    ("claude", "opus", "/model", "Opus"),
    ("claude", "sonnet", "/model", "Sonnet"),
    ("claude", "haiku", "/model", "Haiku"),
    ("codex", "gpt-5.6-terra", "/model gpt-5.6-terra", "Terra"),
    ("codex", "gpt-6-luna", "/model gpt-6-luna", "Luna"),
])
def test_each_agent_gets_its_own_model_command_and_enter(agent, value, command, label):
    keys, want = ms.switch_keys(agent, value)
    assert keys == [(command, True)]
    assert want == label


@pytest.mark.parametrize("agent", ["pi", "copilot", "grok", "antigravity", ""])
def test_an_agent_with_no_in_session_switch_is_refused(agent):
    with pytest.raises(ms.SwitchRefused):
        ms.switch_keys(agent, "opus")


@pytest.mark.parametrize("agent,value", [
    ("claude", "gpt-5.6-terra"),   # another agent's model
    ("claude", "haiku-3"),         # a family the picker never lists
    ("claude", "opus; rm -rf"),    # never typed
    ("codex", "opus"),
    ("claude", ""),
    ("claude", None),
    ("claude", 3),
])
def test_a_model_the_agent_does_not_offer_is_a_bad_request(agent, value):
    with pytest.raises(ValueError):
        ms.switch_keys(agent, value)


def test_the_reasons_name_the_agent():
    assert ms.no_switch_reason("pi") == "Pi can't switch model inside a session"
    assert ms.no_switch_reason("claude") is None
    assert ms.no_switch_reason("codex") is None


def test_the_dialog_is_answered_with_the_digit_of_its_yes_option():
    assert ms.confirm_keys(DIALOG, "Opus") == [("1", False)]


def test_no_dialog_means_nothing_to_answer():
    assert ms.confirm_keys(AFTER, "Opus") is None
    assert ms.confirm_keys([], "Opus") is None


def test_a_dialog_for_another_model_is_never_confirmed():
    with pytest.raises(ms.SwitchRefused):
        ms.confirm_keys(DIALOG, "Sonnet")


def test_a_dialog_showing_reads_as_showing():
    assert ms.dialog_showing(DIALOG) is True
    assert ms.dialog_showing(PICKER) is True
    assert ms.dialog_showing(AFTER) is False


DOWN, UP = "[B", "[A"


@pytest.mark.parametrize("label,keys", [
    ("Opus", [(UP, False), (UP, False), ("s", False)]),
    ("Fable", [(UP, False), ("s", False)]),
    ("Sonnet", [("s", False)]),
    ("Haiku", [(DOWN, False), ("s", False)]),
])
def test_the_picker_row_is_taken_with_its_session_only_key(label, keys):
    assert ms.picker_keys(PICKER, label) == keys


def test_the_picker_is_never_answered_with_enter():
    for label in ("Opus", "Fable", "Sonnet"):
        assert all(chr(13) not in text and not enter for text, enter in ms.picker_keys(PICKER, label))


def test_no_picker_or_a_half_painted_one_means_nothing_to_press_yet():
    assert ms.picker_keys(AFTER, "Opus") is None
    assert ms.picker_keys(PICKER[:-1], "Opus") is None


def test_a_picker_with_no_session_only_key_is_refused():
    old = PICKER[:-1] + ["  Enter to confirm · Esc to exit"]
    with pytest.raises(ms.SwitchRefused, match="default is unchanged"):
        ms.picker_keys(old, "Opus")


def test_a_model_the_picker_does_not_list_is_refused():
    with pytest.raises(ms.SwitchRefused, match="no Luna row"):
        ms.picker_keys(PICKER, "Luna")


@pytest.mark.parametrize("content,model_id", [
    # Claude Code 2.1.322 writes the name in backticks...
    ("<local-command-stdout>Set model to `Opus 5.5` and saved as your default for new sessions"
     "</local-command-stdout>", "claude-opus-5-5"),
    # ...older builds in ANSI bold.
    ("<local-command-stdout>Set model to \x1b[1mSonnet 5.5\x1b[22m and saved as your default"
     " for new sessions</local-command-stdout>", "claude-sonnet-5-5"),
    ("<local-command-stdout>Set model to Fable 5.2</local-command-stdout>", "claude-fable-5-2"),
    # Claude Code 2.1.323's session-only switch.
    ("<local-command-stdout>Set model to `Haiku 5.5` for this session only</local-command-stdout>",
     "claude-haiku-5-5"),
    ("<local-command-stdout>Kept model as Opus</local-command-stdout>", None),
    ("hello", None),
])
def test_the_transcript_line_a_switch_writes_names_the_model(content, model_id):
    assert ms.set_model_id(content) == model_id


def test_a_picker_footer_wrapped_on_a_phone_terminal_still_offers_the_session_only_key():
    assert ms.picker_keys(PICKER_NARROW, "Haiku") == [(DOWN, False)] * 4 + [("s", False)]
    assert ms.picker_keys(PICKER_NARROW, "Opus") == [(DOWN, False), ("s", False)]


def test_the_wide_picker_with_short_row_names_is_read():
    assert ms.picker_keys(PICKER_WIDE, "Sonnet") == [(DOWN, False)] * 3 + [("s", False)]
    assert ms.picker_keys(PICKER_WIDE, "Fable") == [(DOWN, False)] * 2 + [("s", False)]


def test_a_footer_wrapped_but_not_fully_painted_is_not_yet_decided():
    assert ms.picker_keys(PICKER_NARROW[:-1], "Opus") is None


def test_a_wrapped_footer_without_the_session_only_key_is_still_refused():
    old = PICKER_NARROW[:-2] + ["   Enter to set as default ·", "   Esc to cancel"]
    with pytest.raises(ms.SwitchRefused, match="default is unchanged"):
        ms.picker_keys(old, "Opus")


@pytest.mark.parametrize("picker", [PICKER_337, PICKER_337_NARROW])
def test_the_reworded_footer_is_still_read(picker):
    assert ms.picker_keys(picker, "Sonnet")[-1] == ("s", False)


@pytest.mark.parametrize("picker", [PICKER_353, PICKER_353_NARROW])
def test_the_lower_case_footer_is_read_and_takes_the_session_only_key(picker):
    keys = ms.picker_keys(picker, "Fable")
    assert keys is not None and keys[-1] == ("s", False)
    assert all(text != chr(13) for text, _enter in keys)


def test_a_lower_case_footer_is_not_decided_until_its_end_has_painted():
    half = PICKER_353[:-1] + ["  ↑/↓ to navigate · s to use this session only · enter to save"]
    assert ms.picker_keys(half, "Opus") is None


def test_a_lower_case_footer_without_the_session_only_key_is_refused():
    old = PICKER_353[:-1] + ["  enter to confirm · esc to exit"]
    with pytest.raises(ms.SwitchRefused):
        ms.picker_keys(old, "Opus")


def test_the_5_6_picker_and_its_confirmation_line_are_read():
    assert ms.picker_keys(PICKER_354, "Sonnet") == [(DOWN, False)] * 2 + [("s", False)]
    assert ms.picker_keys(PICKER_354, "Opus") == [("s", False)]
    applied = ["❯ /model", "  ⎿  Set model to Sonnet 5.6 for this session only", ""]
    assert ms.screen_reports_switch(applied, "Sonnet")
    for name, model_id in (("Sonnet 5.6", "claude-sonnet-5-6"), ("Opus 5.6", "claude-opus-5-6")):
        line = f"<local-command-stdout>Set model to `{name}` for this session only</local-command-stdout>"
        assert ms.set_model_id(line) == model_id


@pytest.mark.parametrize("tick", ["✔", "✓"])
def test_either_tick_on_the_current_model_is_stripped_from_its_row(tick):
    picker = [line.replace("✔", tick) for line in PICKER]
    rows, _session_only = ms._picker_rows(picker)
    assert (True, "Sonnet 5.5") in rows


@pytest.mark.parametrize("lines,label,reported", [
    (AFTER, "Opus", True),
    # The probed line: a no-break space after the elbow, wrapped when narrow.
    (["❯ /model", "  ⎿ \xa0Set model to Opus 5.5 for this", "     session only", ""], "Opus", True),
    (AFTER, "Sonnet", False),
    (["❯ /model", "  ⎿  Kept model as Opus 5.5"], "Opus", False),
    # An earlier switch's line is not the answer to the /model typed after it.
    (AFTER[:2] + ["❯ /model", "  Select model"], "Opus", False),
    ([], "Opus", False),
])
def test_the_screen_reports_a_switch_only_under_the_last_model_command(lines, label, reported):
    assert ms.screen_reports_switch(lines, label) is reported


def test_a_command_left_typed_in_the_prompt_is_cleared():
    slash_menu = ["❯ /model", "─" * 30, "  ❯ /model        Set the AI model for Claude Code"]
    assert ms.stray_input_keys(slash_menu) == [(ms.ESCAPE, False), (ms.CLEAR_LINE, False)]


def test_an_empty_prompt_or_the_owners_own_text_is_left_alone():
    assert ms.stray_input_keys(AFTER) is None
    assert ms.stray_input_keys(["❯ fix the failing test"]) is None
    assert ms.stray_input_keys([]) is None
