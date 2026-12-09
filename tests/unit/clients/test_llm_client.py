"""The local-llm-hub chat loopback client (`src.clients.llm`, issue #210).

Thin ``requests`` wrapper (via ``_loopback_http``) over the hub's OpenAI-shape
``/v1/chat/completions`` plus pure URL / payload / extraction helpers — so we
stub the shared pooled ``_loopback_http.SESSION.request`` (issue #605) for
the round-trip and assert the error mapping, and exercise the builders
directly.
"""

from __future__ import annotations

import pytest

from src.clients import _loopback_http
from src.clients import llm as llm_client


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


@pytest.fixture(autouse=True)
def _fresh_hub_state():
    """Each test meets the hub's model list and the once-per-feature notes anew."""
    llm_client._models_cache.clear()
    llm_client._noted.clear()
    yield
    llm_client._models_cache.clear()
    llm_client._noted.clear()


def _completion(content):
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


def test_chat_url_builds_path():
    assert (
        llm_client.chat_url("http://127.0.0.1:8000/")
        == "http://127.0.0.1:8000/v1/chat/completions"
    )


def test_payload_uses_haiku_and_driving_prompt():
    p = llm_client.build_summary_payload("a long reply")
    assert p["model"] == "claude-haiku-4-5"
    assert p["stream"] is False
    assert p["messages"][0]["role"] == "system"
    assert "driving" in p["messages"][0]["content"].lower()
    assert p["messages"][1] == {"role": "user", "content": "a long reply"}


def test_summarize_returns_trimmed_content(monkeypatch):
    captured = {}

    def fake_request(method, url, **kwargs):
        captured["url"] = url
        captured["json"] = kwargs.get("json")
        captured["verify"] = kwargs.get("verify")
        return _Resp(200, _completion("  Ship it. Decide: merge now?  "))

    monkeypatch.setattr(_loopback_http.SESSION, "request", fake_request)
    out = llm_client.summarize("http://127.0.0.1:8000", "a long reply", feature="t")
    assert out == "Ship it. Decide: merge now?"
    assert captured["url"] == "http://127.0.0.1:8000/v1/chat/completions"
    assert captured["json"]["messages"][1]["content"] == "a long reply"
    # Plain HTTP loopback — the hub serves no TLS, so verify stays True.
    assert captured["verify"] is True


def test_summarize_handles_list_content(monkeypatch):
    monkeypatch.setattr(
        _loopback_http.SESSION, "request",
        lambda *a, **k: _Resp(200, _completion(
            [{"type": "text", "text": "Gist here."}]
        )),
    )
    assert llm_client.summarize("http://127.0.0.1:8000", "x", feature="t") == "Gist here."


def test_summarize_empty_completion_raises_502(monkeypatch):
    monkeypatch.setattr(
        _loopback_http.SESSION, "request",
        lambda *a, **k: _Resp(200, _completion("   ")),
    )
    with pytest.raises(llm_client.LlmError) as exc:
        llm_client.summarize("http://127.0.0.1:8000", "x", feature="t")
    assert exc.value.status == 502


def test_summarize_connection_failure_raises_503(monkeypatch):
    def fake_request(method, url, **kwargs):
        raise _loopback_http.requests.RequestException("connection refused")

    monkeypatch.setattr(_loopback_http.SESSION, "request", fake_request)
    with pytest.raises(llm_client.LlmError) as exc:
        llm_client.summarize("http://127.0.0.1:8000", "x", feature="t")
    assert exc.value.status == 503


HUB = "http://127.0.0.1:8000"


def _models(*rows):
    return {"object": "list", "data": [{"id": i, "backend": b} for i, b in rows]}


def _hub(monkeypatch, models, *, chat=None, chat_status=200):
    """A hub stub: ``GET /v1/models`` answers ``models``; any POST answers ``chat``."""
    calls = []

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method == "GET":
            return _Resp(200, models)
        return _Resp(chat_status, chat if chat is not None else _completion("ok"))

    monkeypatch.setattr(_loopback_http.SESSION, "request", fake_request)
    return calls


def test_client_headers_name_app_and_feature():
    assert llm_client.client_headers("proof-judge") == {"X-Client-Id": "app-launcher/proof-judge"}


def test_chat_and_model_list_requests_carry_the_caller_identity(monkeypatch):
    calls = _hub(monkeypatch, _models(("claude-haiku-4-5", "claude")))
    llm_client.summarize(HUB, "x", feature="failure-summary")
    assert [m for m, _, _ in calls] == ["GET", "POST"]
    assert all(kw["headers"] == {"X-Client-Id": "app-launcher/failure-summary"} for _, _, kw in calls)


def test_image_call_carries_the_caller_identity(monkeypatch):
    calls = _hub(
        monkeypatch, _models(("claude-haiku-4-5", "claude")), chat={"content": [{"type": "text", "text": "ok"}]}
    )
    llm_client.ask_with_images(
        HUB, "claude-haiku-4-5", "sys", "q", ["aGk="], feature="proof-judge", max_tokens=5, timeout=5.0
    )
    assert [kw["headers"]["X-Client-Id"] for _, _, kw in calls] == ["app-launcher/proof-judge"] * 2


@pytest.mark.parametrize("module, call", [
    ("hub_health", lambda m: m._fetch(HUB)),
    ("hub_token_history", lambda m: m.fetch(HUB, "2026-01-01", "2026-01-02")),
    ("tts", lambda m: m.health(HUB)),
    ("hub_url", lambda m: m.check(HUB)),
])
def test_the_other_hub_clients_name_their_feature(monkeypatch, module, call):
    import importlib

    mod = importlib.import_module(f"src.clients.{module}")
    seen = []

    def fake_request(method, url, **kwargs):
        seen.append(kwargs.get("headers"))
        return _Resp(200, {"ok": True, "status": "ok", "days": [], "cache": {}})

    monkeypatch.setattr(_loopback_http.SESSION, "request", fake_request)
    try:
        call(mod)
    except Exception:  # the reply shape is not under test, the header is
        pass
    assert seen and seen[0]["X-Client-Id"].startswith("app-launcher/")


def test_unserved_default_uses_a_served_chat_model(monkeypatch):
    calls = _hub(monkeypatch, _models(("whisper-large", "whisper"), ("claude-sonnet-4-6", "claude")))
    llm_client.summarize(HUB, "x", feature="tts-summary")
    post = [kw for m, _, kw in calls if m == "POST"][0]
    assert post["json"]["model"] == "claude-sonnet-4-6"


def test_nothing_served_skips_with_one_warning_naming_the_feature(monkeypatch, caplog):
    calls = _hub(monkeypatch, _models(("whisper-large", "whisper"), ("some-model", "whisper")))
    caplog.set_level("DEBUG", logger=llm_client.logger.name)
    for _ in range(3):
        with pytest.raises(llm_client.LlmSkipped):
            llm_client.summarize(HUB, "x", feature="failure-summary")
    assert not [c for c in calls if c[0] == "POST"]
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "failure-summary" in warnings[0].getMessage()


def test_image_call_without_the_image_model_is_skipped(monkeypatch):
    calls = _hub(monkeypatch, _models(("claude-sonnet-4-6", "claude")))
    with pytest.raises(llm_client.LlmSkipped):
        llm_client.ask_with_images(
            HUB, "claude-haiku-4-5", "sys", "q", ["aGk="], feature="proof-judge", max_tokens=5, timeout=5.0
        )
    assert not [c for c in calls if c[0] == "POST"]


def test_unreadable_model_list_sends_the_call_as_before(monkeypatch):
    calls = _hub(monkeypatch, {"unexpected": True})
    llm_client.summarize(HUB, "x", feature="tts-summary")
    assert [kw for m, _, kw in calls if m == "POST"][0]["json"]["model"] == "claude-haiku-4-5"


def test_unknown_model_answer_is_logged_once_per_feature_with_the_hubs_reason(monkeypatch, caplog):
    class _Refused(_Resp):
        def json(self):
            return {"detail": "unknown model 'claude-haiku-4-5'"}

    def fake_request(method, url, **kwargs):
        if method == "GET":
            return _Resp(200, {"unexpected": True})
        return _Refused(400)

    monkeypatch.setattr(_loopback_http.SESSION, "request", fake_request)
    caplog.set_level("DEBUG", logger=llm_client.logger.name)
    for feature in ("tts-summary", "tts-summary", "failure-summary"):
        with pytest.raises(llm_client.LlmError):
            llm_client.summarize(HUB, "x", feature=feature)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 2
    assert "tts-summary" in warnings[0] and "unknown model 'claude-haiku-4-5'" in warnings[0]
    assert "failure-summary" in warnings[1]
