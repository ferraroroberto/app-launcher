"""The session model display name (#1383): derived from spawn flags and, for
Codex, its OSC title -- and never guessed."""

from __future__ import annotations

import pytest

from src.session_model import (
    attach_models,
    on_neon,
    remember_switch,
    session_model_label,
)


@pytest.mark.parametrize("session,expected", [
    # Claude: only the spawn flag knows.
    ({"agent": "claude", "flags": "--permission-mode auto --model opus --effort high"}, "Opus"),
    ({"agent": "claude", "flags": "--model sonnet"}, "Sonnet"),
    ({"agent": "claude", "flags": "--model fable"}, "Fable"),
    # No flag = the agent's default model: nothing to show, not a guess.
    ({"agent": "claude", "flags": "--permission-mode auto"}, None),
    ({"agent": "claude", "flags": ""}, None),
    ({"agent": "claude"}, None),
    # An id the catalog doesn't know is not shown.
    ({"agent": "claude", "flags": "--model claude-opus-9"}, None),
    # The model that last answered (read from the transcript) comes first: it
    # covers a resume / default-model session and follows an in-session /model.
    ({"agent": "claude", "flags": "", "transcript_model": "claude-opus-5-5"}, "Opus"),
    ({"agent": "claude", "flags": "--permission-mode auto", "transcript_model": "claude-fable-5-1"}, "Fable"),
    ({"agent": "claude", "flags": "--model opus", "transcript_model": "claude-sonnet-5-5"}, "Sonnet"),
    # Not answered yet: the spawn flag, then nothing.
    ({"agent": "claude", "flags": "--model opus", "transcript_model": None}, "Opus"),
    ({"agent": "claude", "flags": "", "transcript_model": None}, None),
    # The legacy Haiku is named too: a session can be switched onto it.
    ({"agent": "claude", "flags": "--model opus", "transcript_model": "claude-haiku-5-5"}, "Haiku"),
    ({"agent": "claude", "flags": "--model haiku"}, "Haiku"),
    # A model the catalog lacks is not shown, and the stale flag does not stand in.
    ({"agent": "claude", "flags": "--model opus", "transcript_model": "claude-mystery-1"}, None),
    # A family name must be a whole id segment.
    ({"agent": "claude", "flags": "", "transcript_model": "claude-opusx-5"}, None),
    # Codex and Pi ignore the Claude transcript field.
    ({"agent": "codex", "flags": "--model gpt-5.6-terra", "transcript_model": "claude-opus-5-5"}, "Terra"),
    ({"agent": "pi", "flags": "", "transcript_model": "claude-opus-5-5"}, None),
    # Agent missing from the payload defaults to Claude, like the launcher.
    ({"flags": "--model opus"}, "Opus"),
    # Codex: flag, or the live title, which wins (an in-session /model switch).
    ({"agent": "codex", "flags": "--model gpt-5.6-terra -c x=1"}, "Terra"),
    ({"agent": "codex", "flags": "--model gpt-5.6-terra", "live_title": "proj | gpt-5.6-sol"}, "Sol"),
    ({"agent": "codex", "flags": "", "live_title": "proj | gpt-6-astra high"}, "Astra"),
    ({"agent": "codex", "flags": "", "live_title": "proj"}, None),
    ({"agent": "codex", "flags": "", "live_title": "proj | something-else"}, None),
    ({"agent": "codex", "flags": "--model gpt-6-luna", "live_title": "proj | unknown-model"}, "Luna"),
    # Pi: the provider-qualified model arg.
    ({"agent": "pi", "flags": "--provider openai-codex --model openai-codex/gpt-5.6-sol --thinking high"}, "Sol"),
    ({"agent": "pi", "flags": "--provider claude-agent-sdk --model claude-agent-sdk/claude-opus-5"}, "Opus"),
    ({"agent": "pi", "flags": "--model nonsense/x"}, None),
    # Agents with no per-launch model.
    ({"agent": "copilot", "flags": "--model opus"}, None),
    ({"agent": "grok", "flags": ""}, None),
])
def test_session_model_label(session, expected):
    assert session_model_label(session) == expected


def test_attach_models_returns_new_dicts():
    live = [{"agent": "claude", "flags": "--model opus"}]
    out = attach_models(live)
    assert out == [{"agent": "claude", "flags": "--model opus", "model": "Opus"}]
    assert "model" not in live[0]


def test_a_confirmed_switch_holds_until_the_transcript_reports_a_model():
    """A session with no prompt sent has no state row, so its row would fall
    back to the spawn flag and undo the switch on the next poll."""
    row = {"session_id": "switched-1", "agent": "claude", "flags": "--model sonnet"}
    remember_switch("switched-1", "Opus")
    assert attach_models([row])[0]["model"] == "Opus"
    assert attach_models([{**row, "transcript_model": "claude-haiku-5-5"}])[0]["model"] == "Haiku"
    assert attach_models([row])[0]["model"] == "Sonnet"


def test_antigravity_card_names_the_model_from_its_spawn_flags():
    from src.launching import agy_models

    session = {"agent": "antigravity", "flags": "--model gemini-4-neon --effort xhigh --sandbox"}
    # Before the catalog has been read no name is guessed from the id.
    assert session_model_label(session) is None
    agy_models.antigravity_specs()
    assert session_model_label(session) == "Gemini 4 Neon"
    assert session_model_label({"agent": "antigravity", "flags": "--sandbox"}) is None
    assert session_model_label({"agent": "antigravity", "flags": "--model unlisted-model"}) is None


@pytest.mark.parametrize("session,expected", [
    ({"agent": "antigravity", "flags": "--model gemini-4-neon --effort xhigh"}, True),
    ({"agent": "antigravity", "flags": "--model gemini-pro-orchestrator-neon"}, True),
    # An agy lane on another model, or with no model flag, is not on Neon.
    ({"agent": "antigravity", "flags": "--model gemini-3-pro"}, False),
    ({"agent": "antigravity", "flags": "--sandbox"}, False),
    # Only the Antigravity agent runs Neon; a Claude lane never does.
    ({"agent": "claude", "flags": "--model neon"}, False),
    ({"flags": "--model gemini-4-neon"}, False),
])
def test_on_neon_needs_an_antigravity_lane_launched_on_a_neon_model(session, expected):
    assert on_neon(session) is expected
