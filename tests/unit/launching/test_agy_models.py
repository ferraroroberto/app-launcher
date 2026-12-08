"""The Antigravity model catalog: `agy models` rows grouped into launchable families."""

from __future__ import annotations

import pytest

from src.launching import agy_models
from tests.conftest import AGY_MODELS_OUTPUT


def test_rows_group_into_families_with_the_efforts_they_list():
    specs = agy_models.parse_models(AGY_MODELS_OUTPUT)
    assert list(specs) == ["gemini-4-neon", "gemini-4-carbon", "gemini-pro-orchestrator-neon"]
    neon = specs["gemini-4-neon"]
    assert neon["label"] == "Gemini 4 Neon"
    # Listed high, xhigh, low in the output; the catalog orders them low to high.
    assert neon["efforts"] == ("low", "high", "xhigh")
    assert specs["gemini-4-carbon"]["efforts"] == ("medium", "high")


def test_a_row_with_no_effort_suffix_is_its_own_family_and_takes_no_effort():
    orchestrator = agy_models.parse_models(AGY_MODELS_OUTPUT)["gemini-pro-orchestrator-neon"]
    assert orchestrator["label"] == "Orchestrator (Neon)"
    assert orchestrator["efforts"] == ()
    assert "default_effort" not in orchestrator


def test_lines_that_are_not_model_rows_are_skipped():
    assert agy_models.parse_models("Fetching available models...\n\nnot a row\n") == {}


def test_the_pickers_offer_only_neon_and_the_orchestrator():
    specs = agy_models.antigravity_specs()
    assert list(specs) == ["gemini-4-neon", "gemini-pro-orchestrator-neon"]
    assert specs["gemini-4-neon"]["efforts"] == ("low", "high", "xhigh")
    assert all(spec["available"] for spec in specs.values())
    assert "gemini-4-carbon" not in specs


def test_a_family_agy_stops_listing_is_offered_as_unavailable(monkeypatch):
    only_neon = "gemini-4-neon-high\tGemini 4 Neon (High)\n"
    monkeypatch.setattr(agy_models, "_read", lambda: agy_models.parse_models(only_neon))
    specs = agy_models.antigravity_specs()
    assert list(specs) == ["gemini-4-neon", "gemini-pro-orchestrator-neon"]
    assert specs["gemini-pro-orchestrator-neon"]["available"] is False
    assert specs["gemini-pro-orchestrator-neon"]["unavailable_reason"]


def test_a_hidden_model_still_resolves_its_label():
    agy_models.antigravity_specs()
    assert agy_models.model_label("gemini-4-carbon") == "Gemini 4 Carbon"
    assert agy_models.model_label("gemini-4-carbon-high") == "Gemini 4 Carbon"


def test_the_catalog_and_labels_come_from_the_last_read():
    assert agy_models.model_label("gemini-4-neon") is None  # never read yet: nothing is guessed
    agy_models.antigravity_specs()
    assert agy_models.antigravity_specs(refresh=False)["gemini-4-neon"]["efforts"] == ("low", "high", "xhigh")
    assert agy_models.model_label("gemini-4-neon") == "Gemini 4 Neon"
    # A suffixed id (what agy itself reports) names the same model.
    assert agy_models.model_label("gemini-4-neon-xhigh") == "Gemini 4 Neon"
    assert agy_models.model_label("no-such-model") is None


def test_a_failed_read_is_reported_not_turned_into_an_empty_catalog(monkeypatch):
    def broken():
        raise RuntimeError("agy is not installed")

    monkeypatch.setattr(agy_models, "_read", broken)
    assert agy_models.antigravity_specs() == {}
    assert agy_models.last_error() == "agy is not installed"


def test_a_failed_refresh_keeps_the_previous_catalog_and_backs_off(monkeypatch):
    good = agy_models.antigravity_specs()
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("timed out")

    monkeypatch.setattr(agy_models, "_read", broken)
    monkeypatch.setattr(agy_models, "_TTL_SECONDS", 0.0)  # every read is due
    assert agy_models.antigravity_specs() == good
    assert agy_models.antigravity_specs() == good
    assert len(calls) == 1, "a second request inside the back-off must not run agy again"
    assert agy_models.last_error() == "timed out"


def test_the_cheap_read_never_runs_agy(monkeypatch):
    def forbidden():
        raise AssertionError("agy was run")

    monkeypatch.setattr(agy_models, "_read", forbidden)
    assert agy_models.antigravity_specs(refresh=False) == {}


@pytest.mark.parametrize("output", ["", "Fetching available models...\n"])
def test_an_empty_list_from_agy_is_an_error(monkeypatch, output):
    class Done:
        returncode = 0
        stdout = output.encode()
        stderr = b""

    monkeypatch.undo()  # the autouse fake of `_read`
    monkeypatch.setattr(agy_models.shutil, "which", lambda *_a, **_k: "agy.exe")
    monkeypatch.setattr(agy_models.subprocess, "run", lambda *_a, **_k: Done())
    with pytest.raises(RuntimeError, match="no model list"):
        agy_models._read()
