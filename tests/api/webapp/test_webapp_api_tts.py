"""/api/tts/* — read-aloud hub TTS proxy (issues #203, #206).

``POST /api/tts/speak`` streams the reply as headerless PCM16 from the hub
(``audio/L16`` + ``X-Sample-Rate``) so the browser plays it through the Web
Audio API as it synthesizes (#206). ``/api/tts/health`` is a cheap up/down
probe the SPA gates the 🔊 button's hub path on. The tts client is mocked (see
conftest ``overrides["tts"]``); the streaming POST mocks ``httpx`` directly,
mirroring ``test_webapp_api_transcribe.py``'s SSE proxy.
"""

from __future__ import annotations

import pytest


class TestTtsGate:
    """``/api/tts/speak`` and ``/api/tts/summarize`` carry the terminal's
    Tailscale-only + passkey gate (the text is the agent's reply — terminal
    content). The TestClient connects as host 'testclient' (not loopback, not
    tailnet), so both are refused. ``/api/tts/health`` is innocuous and stays
    ungated."""

    def test_speak_refused_off_tailnet(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/tts/speak", json={"text": "hello"})
        assert resp.status_code == 403

    def test_summarize_refused_off_tailnet(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/tts/summarize", json={"text": "hello"})
        assert resp.status_code == 403

    def test_health_allowed_off_tailnet(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.get("/api/tts/health")
        assert resp.status_code == 200
        assert resp.json()["available"] is True


class TestTtsSummarize:
    """``/api/tts/summarize`` condenses the agent's reply via the hub's
    claude-haiku-4-5 (issue #210). Bypass the terminal gate (covered by
    TestTtsGate) by treating the TestClient host as loopback."""

    @pytest.fixture(autouse=True)
    def _bypass_gate(self, monkeypatch):
        from src import middleware
        monkeypatch.setattr(
            middleware.trust,
            "LOOPBACK_HOSTS",
            frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
        )

    def test_returns_summary(self, webapp_client):
        client, _, overrides = webapp_client
        overrides["llm"].summarize.return_value = "Ship it. Decide: merge now?"
        resp = client.post("/api/tts/summarize", json={"text": "a long reply"})
        assert resp.status_code == 200
        assert resp.json() == {"summary": "Ship it. Decide: merge now?"}
        # The hub base + the reply text are forwarded to the chat client.
        args = overrides["llm"].summarize.call_args.args
        assert args[0] == "http://127.0.0.1:8000"
        assert args[1] == "a long reply"

    def test_empty_text_rejected(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/tts/summarize", json={"text": "   "})
        assert resp.status_code == 400

    def test_disabled_when_url_unset(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.llm_hub_enabled = False
        resp = client.post("/api/tts/summarize", json={"text": "hi"})
        assert resp.status_code == 503

    def test_hub_error_maps_to_status(self, webapp_client):
        client, _, overrides = webapp_client
        llm = overrides["llm"]
        llm.summarize.side_effect = llm.LlmError("hub unreachable", status=503)
        resp = client.post("/api/tts/summarize", json={"text": "hi"})
        assert resp.status_code == 503


class TestTtsHealth:
    def test_available_when_hub_ok(self, webapp_client):
        client, _, overrides = webapp_client
        overrides["tts"].health.return_value = True
        resp = client.get("/api/tts/health")
        assert resp.json() == {"available": True}
        assert overrides["tts"].health.call_args.args[0] == "http://127.0.0.1:8000"

    def test_unavailable_when_hub_down(self, webapp_client):
        client, _, overrides = webapp_client
        tts = overrides["tts"]
        tts.health.side_effect = tts.TtsError("hub unreachable", status=503)
        resp = client.get("/api/tts/health")
        assert resp.status_code == 200
        assert resp.json() == {"available": False}

    def test_unavailable_when_url_unset(self, webapp_client):
        client, app, overrides = webapp_client
        app.state.webapp_config.llm_hub_enabled = False
        resp = client.get("/api/tts/health")
        assert resp.json() == {"available": False}
        overrides["tts"].health.assert_not_called()


class TestTtsSpeak:
    """Treat the TestClient host as loopback so the terminal gate is skipped
    and the streaming PCM proxy logic is exercised (gate covered by
    TestTtsGate)."""

    @pytest.fixture(autouse=True)
    def _bypass_gate(self, monkeypatch):
        from src import middleware
        monkeypatch.setattr(
            middleware.trust,
            "LOOPBACK_HOSTS",
            frozenset({"testclient", "127.0.0.1", "::1", "localhost"}),
        )

    def _mock_httpx(self, monkeypatch, *, status_code=200, pcm=b"\x01\x02\x03\x04",
                    sample_rate="24000"):
        """Install a fake httpx.AsyncClient whose stream() yields `pcm` and
        carries an X-Sample-Rate header (matching the hub's PCM stream)."""
        from app.webapp.routers import voice_ocr_tts as voice_ocr_tts_router

        captured = {}

        class _FakeStream:
            def __init__(self):
                self.status_code = status_code
                self.headers = {"x-sample-rate": sample_rate}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def aiter_bytes(self):
                yield pcm

            async def aread(self):
                return b""

        class _FakeClient:
            def __init__(self, *a, **k):
                pass

            async def aclose(self):
                pass

            def stream(self, method, url, **kwargs):
                captured["method"] = method
                captured["url"] = url
                captured["json"] = kwargs.get("json")
                captured["headers"] = kwargs.get("headers")
                return _FakeStream()

        monkeypatch.setattr(voice_ocr_tts_router.httpx, "AsyncClient", _FakeClient)
        return captured

    def test_streams_pcm_with_orpheus_payload(self, webapp_client, monkeypatch):
        client, _, overrides = webapp_client
        # The router's llm client is a mock; the header builder is the real one.
        from src.clients import llm as real_llm

        overrides["llm"].client_headers.side_effect = real_llm.client_headers
        captured = self._mock_httpx(monkeypatch, pcm=b"\xc2\xff\xc0\xff", sample_rate="24000")
        with client.stream("POST", "/api/tts/speak", json={"text": "ship it"}) as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("audio/L16")
            # The hub's PCM sample rate is forwarded so the client can decode it.
            assert resp.headers["x-sample-rate"] == "24000"
            body = b"".join(resp.iter_bytes())
        assert body == b"\xc2\xff\xc0\xff"
        # The upstream call is the hub's OpenAI-shape speech endpoint with the
        # streamed-PCM Orpheus payload.
        assert captured["method"] == "POST"
        assert captured["url"] == "http://127.0.0.1:8000/v1/audio/speech"
        assert captured["json"]["model"] == "orpheus"
        assert captured["json"]["input"] == "ship it"
        assert captured["json"]["response_format"] == "pcm"
        assert captured["json"]["stream_format"] == "audio"
        assert captured["headers"] == {"X-Client-Id": "app-launcher/tts-speak"}

    def test_voice_forwarded(self, webapp_client, monkeypatch):
        client, _, _ = webapp_client
        captured = self._mock_httpx(monkeypatch)
        with client.stream(
            "POST", "/api/tts/speak", json={"text": "hi", "voice": "leo"}
        ) as resp:
            b"".join(resp.iter_bytes())
        assert captured["json"]["voice"] == "leo"

    def test_upstream_error_maps_to_502(self, webapp_client, monkeypatch):
        """A hub error before streaming begins surfaces as a clean 502 (the JS
        falls back to Web Speech)."""
        client, _, _ = webapp_client
        self._mock_httpx(monkeypatch, status_code=502, pcm=b"should-not-appear")
        resp = client.post("/api/tts/speak", json={"text": "x"})
        assert resp.status_code == 502

    def test_empty_text_rejected(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.post("/api/tts/speak", json={"text": "   "})
        assert resp.status_code == 400

    def test_disabled_when_url_unset(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.llm_hub_enabled = False
        resp = client.post("/api/tts/speak", json={"text": "hello"})
        assert resp.status_code == 503


class TestStatusTtsFlag:
    def test_status_reports_tts_enabled(self, webapp_client):
        client, _, _ = webapp_client
        resp = client.get("/api/status")
        assert resp.status_code == 200
        assert resp.json()["tts"] is True

    def test_status_reports_tts_disabled(self, webapp_client):
        client, app, _ = webapp_client
        app.state.webapp_config.llm_hub_enabled = False
        resp = client.get("/api/status")
        assert resp.status_code == 200
        assert resp.json()["tts"] is False
