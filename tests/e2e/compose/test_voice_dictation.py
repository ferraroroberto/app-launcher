"""Regression pin for issues #165 / #168 (compose-bar voice dictation).

The feature: a ``🎤`` button inside the compose bar records the mic and
drops the transcript into the compose ``<textarea>`` for review — never
straight into the PTY. The preferred flow (#168) streams: create a voice
session, POST chunks, and revise the dictated span live from a Server-Sent
-Events stream of rolling ``partial`` transcripts, settling on ``finish``.
If streaming setup fails it falls back to the #165 single-shot ``/upload``.

The harness connects from loopback, so the terminal opens as the PC mirror
(``isMirror`` true) and the composer starts hidden, with the mic disabled
because the disposable webapp has no voice-transcriber. As in
``test_compose_bar.py`` we un-hide the composer and enable the mic, then
drive the real handlers — the record/transcribe logic is not mirror-gated,
only the composer's visibility is.

``MediaRecorder`` + ``getUserMedia`` aren't available/grantable in headless
WebKit, so both are stubbed via an init script; the transcribe endpoints
(create / events SSE / chunk / finish, and the single-shot fallback) are
mocked with ``page.route`` so no live voice-transcriber on :8443 is needed.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e._audio_mock import RECORDER_BASE_JS
from tests.e2e.fixtures.dictation import force_mic_on
from tests.e2e.fixtures.ui import open_session_row
from tests.e2e.fixtures.waits import BUILD_READOUT_MS, OVERLAY_OPEN_MS, stable_read

pytestmark = [pytest.mark.smoke, pytest.mark.iphone]

# Stub getUserMedia + MediaRecorder before the SPA loads. The fake recorder
# fires one `dataavailable` then `stop` synchronously on .stop(), mirroring
# the real start→stop→blob flow the handler depends on. It accepts (and
# ignores) the timeslice arg the streaming path passes to .start().
_MEDIA_MOCK = """
(() => {
  navigator.mediaDevices = navigator.mediaDevices || {};
  navigator.mediaDevices.getUserMedia = async () => ({
    getTracks: () => [{ stop: () => {} }],
  });
""" + RECORDER_BASE_JS + """  FakeRecorder.isTypeSupported = () => true;
  window.MediaRecorder = FakeRecorder;
})()
"""

# Streamed takes as the real recorder produces them (#1234): one chunk per
# timeslice while recording (every 100 ms here, not the production 1 s, to
# keep the test short), numbered so the server side can check none is lost,
# plus the final flush on stop. Each chunk upload is held 400 ms in the page
# before it leaves: the owner's own takes on 2026-09-25 logged 3-5 s per 1 s
# chunk in slow-requests.log, so the drain always ran behind the recording.
_STREAMING_MEDIA_MOCK = """
(() => {
  window.__chunksEmitted = 0;
  window.__tracksStopped = 0;
  navigator.mediaDevices = navigator.mediaDevices || {};
  navigator.mediaDevices.getUserMedia = async () => ({
    getTracks: () => [{ stop: () => { window.__tracksStopped++; } }],
  });
""" + RECORDER_BASE_JS + """  class StreamingRecorder extends FakeRecorder {
    _emit() {
      const n = window.__chunksEmitted++;
      const da = this._listeners['dataavailable'];
      if (da) da({ data: new Blob(['chunk-' + n], { type: this.mimeType }) });
    }
    start(_timeslice) {
      this.state = 'recording';
      this._timer = setInterval(() => this._emit(), 100);
    }
    stop() {
      this.state = 'inactive';
      clearInterval(this._timer);
      this._emit();
      const st = this._listeners['stop'];
      if (st) st();
    }
  }
  StreamingRecorder.isTypeSupported = () => true;
  window.MediaRecorder = StreamingRecorder;
  // Chunk labels travel as a header too: WebKit's Playwright does not expose
  // a Blob request body to the route handler.
  const realFetch = window.fetch.bind(window);
  window.fetch = async (url, opts) => {
    if (String(url).endsWith('/chunk') && opts && opts.body instanceof Blob) {
      const label = await opts.body.text();
      const headers = new Headers(opts.headers || {});
      headers.set('x-e2e-chunk', label);
      opts = Object.assign({}, opts, { headers });
      await new Promise((r) => setTimeout(r, 400));
    }
    return realFetch(url, opts);
  };
})()
"""

_PARTIAL = "live partial text"
_FINAL = "final-{regress} transcript"

# Regression mock for issue #755 (mic leak on leave-terminal mid-recording):
# tracks how many times a stream's track.stop() actually ran, so the test can
# assert the mic was force-released rather than only inferring it indirectly.
_LEAK_MEDIA_MOCK = """
(() => {
  window.__micTracksStopped = 0;
  navigator.mediaDevices = navigator.mediaDevices || {};
  navigator.mediaDevices.getUserMedia = async () => ({
    getTracks: () => [{ stop: () => { window.__micTracksStopped++; } }],
  });
""" + RECORDER_BASE_JS + """  class LeakRecorder extends FakeRecorder {
    stop() {
      this.state = 'inactive';
      const st = this._listeners['stop'];
      if (st) st();
    }
  }
  LeakRecorder.isTypeSupported = () => true;
  window.MediaRecorder = LeakRecorder;
})()
"""


# Arming mock (#1295 follow-up): getUserMedia is held until the test calls
# window.__gumRelease(), then grants a stream or, with __gumDeny set, rejects
# as a denied permission prompt does. Counts every getUserMedia call and every
# recorder start, so repeated taps while arming can be shown to start one.
_ARMING_MEDIA_MOCK = """
(() => {
  window.__gumCalls = 0;
  window.__recorderStarts = 0;
  window.__gumDeny = false;
  navigator.mediaDevices = navigator.mediaDevices || {};
  navigator.mediaDevices.getUserMedia = () => {
    window.__gumCalls++;
    return new Promise((resolve, reject) => {
      window.__gumRelease = () => {
        if (window.__gumDeny) {
          const err = new Error('Permission denied');
          err.name = 'NotAllowedError';
          reject(err);
        } else {
          resolve({ getTracks: () => [{ stop: () => {} }] });
        }
      };
    });
  };
""" + RECORDER_BASE_JS + """  class ArmingRecorder extends FakeRecorder {
    start(_timeslice) { this.state = 'recording'; window.__recorderStarts++; }
    stop() {
      this.state = 'inactive';
      const st = this._listeners['stop'];
      if (st) st();
    }
  }
  ArmingRecorder.isTypeSupported = () => true;
  window.MediaRecorder = ArmingRecorder;
})()
"""


# The single upload's audio, read in the page: WebKit's Playwright does not
# expose a multipart Blob body to the route handler.
_UPLOAD_CAPTURE = r"""
(() => {
  window.__uploaded = null;
  const realFetch = window.fetch.bind(window);
  window.fetch = async (url, opts) => {
    if (/\/api\/transcribe$/.test(String(url)) && opts && opts.body instanceof FormData) {
      const file = [...opts.body.values()].find((v) => v instanceof Blob);
      window.__uploaded = file ? await file.text() : '';
    }
    return realFetch(url, opts);
  };
})()
"""


def _skip_unless_phone(browser_name: str) -> None:
    # The leak-regression test below needs an in-page terminal it can leave
    # and reopen via row-tap WITHOUT a full page reload (so the module-level
    # dictation instance and `_activeInstance` mutex survive the round trip
    # for the second half of the assertion) — that's phone-only since #282;
    # a desktop row-tap opens a dedicated PC mirror window instead.
    if browser_name != "webkit":
        pytest.skip(
            "in-page terminal via row-tap (no reload across close/reopen) "
            "is phone-only since #282"
        )


def _open_terminal(page: Page, base_url: str, sid: str) -> None:
    page.goto(f"{base_url}/?terminal={sid}", wait_until="domcontentloaded")
    page.wait_for_selector("#terminalOverlay:not([hidden])", timeout=OVERLAY_OPEN_MS)
    page.wait_for_function(
        "() => document.getElementById('terminalStatus') "
        "&& document.getElementById('terminalStatus').hidden === true",
        timeout=OVERLAY_OPEN_MS,
    )


def _open_compose_with_record(page: Page) -> None:
    """Un-hide the composer (mirror trick), then enable the mic button."""
    page.evaluate("document.getElementById('terminalComposeBar').hidden = false")
    expect(page.locator("#terminalComposeBar")).to_be_visible()
    force_mic_on(page)


def test_streamed_partials_then_final(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    """🎤 → live SSE partial appears, → stop settles the final transcript (#168).

    #1234: and the take reaches the voice-transcriber whole. With chunk
    uploads running behind the recording, /finish used to be POSTed while
    chunks were still queued (``drainChunks`` returned at once when a drain
    was already running), so the tail of the take was never sent: audio cut,
    text lost. /finish must now arrive only after every chunk, in order.

    #3005: the tap records at once, whatever the speech backend is doing. The
    session create is held open here while the take records; once it answers,
    the chunks recorded meanwhile go up first, so the server still gets the
    whole take from its first chunk."""
    sid = launched_pty_session
    authed_page.add_init_script(_STREAMING_MEDIA_MOCK)
    received: list = []
    at_finish: list = []
    held: dict = {}
    authed_page.route("**/api/transcribe/sessions", lambda route: held.__setitem__("route", route))
    authed_page.route(
        "**/api/transcribe/sessions/vt-1/events*",
        lambda route: route.fulfill(
            status=200, content_type="text/event-stream",
            body='event: partial\ndata: {"version":1,"transcript":"%s"}\n\n' % _PARTIAL,
        ),
    )
    def _chunk(route):
        received.append(route.request.headers.get("x-e2e-chunk"))
        route.fulfill(status=200, content_type="application/json", body='{"raw_bytes": 9}')

    def _finish(route):
        at_finish.append(list(received))
        route.fulfill(
            status=200, content_type="application/json",
            body='{"transcript": "%s", "language": "en"}' % _FINAL,
        )

    authed_page.route("**/api/transcribe/sessions/vt-1/chunk", _chunk)
    authed_page.route("**/api/transcribe/sessions/vt-1/finish", _finish)
    _open_terminal(authed_page, base_url, sid)
    _open_compose_with_record(authed_page)

    record = authed_page.locator("#terminalComposeBar .composer-mic")
    record.click()
    # Recording while the session create is still unanswered, and nothing sent.
    expect(record).to_have_class(re.compile(r"\brecording\b"))
    authed_page.wait_for_function("window.__chunksEmitted >= 4")
    assert "route" in held and not received, "the take waited for the session, or sent audio before it opened"
    held["route"].fulfill(status=200, content_type="application/json", body='{"session_id": "vt-1"}')
    # The SSE partial revises the dictated span live, before stop.
    expect(authed_page.locator("#terminalComposeBar .composer-input")).to_have_value(
        re.compile(re.escape(_PARTIAL)), timeout=10_000
    )
    # A take long enough that the delayed uploads fall several chunks behind.
    authed_page.wait_for_function("window.__chunksEmitted >= 8")

    record.click()
    # finish() settles the canonical transcript into the same span.
    expect(authed_page.locator("#terminalComposeBar .composer-input")).to_have_value(
        _FINAL, timeout=10_000
    )
    expect(authed_page.locator("#terminalComposeBar")).to_be_visible()
    # #3448: the toast is one word, centred, and clear of Send's column, so
    # Send is tappable at once wherever the composer sits on screen.
    toast = authed_page.locator("#toast")
    expect(toast).to_have_text("Transcribed")
    authed_page.set_viewport_size({"width": 390, "height": 844})
    pill = stable_read(toast.bounding_box)
    send = stable_read(authed_page.locator("#terminalComposeBar .composer-send").bounding_box)
    # 8 px: a desktop scrollbar gutter moves the centre by half its 15 px.
    assert abs(pill["x"] + pill["width"] / 2 - 195) <= 8, pill
    assert pill["x"] + pill["width"] <= send["x"], (pill, send)

    # Uploads that fall behind carry every queued chunk in one POST (#1234),
    # so compare the bytes that arrived, joined in arrival order: the whole
    # take, nothing missing, nothing reordered, and all of it before /finish.
    emitted = authed_page.evaluate("window.__chunksEmitted")
    whole_take = "".join(f"chunk-{n}" for n in range(emitted))
    assert emitted >= 8 and len(at_finish) == 1, (emitted, at_finish)
    delivered = "".join(at_finish[0])
    assert delivered == whole_take, (
        f"/finish reached the server with {delivered.count('chunk-')} of "
        f"{emitted} chunks: the tail of the take was never sent ({at_finish[0]})"
    )
    assert len(at_finish[0]) < emitted, (
        f"every chunk went up in its own request ({len(at_finish[0])} POSTs "
        f"for {emitted} chunks): a drain behind the recording must batch"
    )


def test_single_shot_fallback_when_no_session(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    """Create-session failure falls back to the #165 single-shot path.

    #3005: so does a take stopped before its session opens. Recording no
    longer waits for the session, so the second take stops while the create
    is still unanswered: the session is dropped and the take goes up whole,
    every chunk recorded, in one upload.

    The shared recorder (#3017) starts each take on the first tap, at the mic
    grant and nothing else: the take's own timing line has no gap between its
    `mic` and `recording` steps while the create is unanswered, and the mic is
    released after every stop."""
    sid = launched_pty_session
    lines: list[str] = []
    authed_page.on("console", lambda m: lines.append(m.text) if m.type == "info" else None)
    authed_page.add_init_script(_STREAMING_MEDIA_MOCK)
    authed_page.add_init_script(_UPLOAD_CAPTURE)
    # The first create fails → fall back to /api/transcribe; the second is held.
    creates: list = []

    def _create(route):
        creates.append(route)
        if len(creates) == 1:
            route.fulfill(status=503, body="nope")

    authed_page.route("**/api/transcribe/sessions", _create)
    authed_page.route(
        "**/api/transcribe",
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='{"transcript": "%s", "language": "en"}' % _FINAL,
        ),
    )
    _open_terminal(authed_page, base_url, sid)
    _open_compose_with_record(authed_page)

    record = authed_page.locator("#terminalComposeBar .composer-mic")
    record.click()
    # A tap while the mic is still arming is ignored (#1295 follow-up), so
    # the stop tap waits for the recording state.
    expect(record).to_have_class(re.compile(r"\brecording\b"))
    record.click()  # stop → buffered blob → single-shot POST

    box = authed_page.locator("#terminalComposeBar .composer-input")
    expect(box).to_have_value(_FINAL, timeout=10_000)
    expect(authed_page.locator("#toast")).to_have_text("Transcribed")

    # A take stopped while its session create is still unanswered.
    authed_page.evaluate("() => { const t = document.querySelector('#terminalComposeBar .composer-input');"
                         " t.value = ''; t.selectionStart = t.selectionEnd = 0; window.__uploaded = null; }")
    first = authed_page.evaluate("window.__chunksEmitted")
    record.click()
    expect(record).to_have_class(re.compile(r"\brecording\b"))
    authed_page.wait_for_function(f"window.__chunksEmitted >= {first + 4}")
    assert len(creates) == 2, "the second take never asked for a session"
    record.click()
    expect(box).to_have_value(_FINAL, timeout=10_000)
    expect(record).not_to_have_class(re.compile(r"\brecording\b"))
    emitted = authed_page.evaluate("window.__chunksEmitted")
    assert authed_page.evaluate("window.__uploaded") == "".join(f"chunk-{n}" for n in range(first, emitted))
    assert authed_page.evaluate("window.__tracksStopped") == 2, "the mic was not released after each stop"
    timing = [t for t in lines if t.startswith("[dictation] timing from tap:")][-1]
    print("TIMING " + timing)
    marks = {n.strip(): int(ms) for n, ms in re.findall(r"([a-z ]+) (\d+) ms", timing)}
    assert marks["recording"] - marks["mic"] < 100, f"the recorder start waited on something: {timing}"
    assert "still opening at the stop, single upload" in timing, timing


def test_mic_shows_arming_then_recording_and_ignores_taps_meanwhile(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    """The shared composer's mic shows it is arming (#1295 follow-up).

    Recording takes a moment to start, and a tap used to give no feedback, so
    the operator tapped again, and a second tap in that window started a
    second recorder. Now a tap switches the button at once to a pending
    hourglass "Starting…" state that ignores further taps, turns red when the
    recorder is actually capturing, and on a failed start (a denied prompt)
    returns to idle with the existing error toast, never stuck on pending."""
    sid = launched_pty_session
    authed_page.add_init_script(_ARMING_MEDIA_MOCK)
    authed_page.route(
        "**/api/transcribe/sessions",
        lambda route: route.fulfill(status=503, body="nope"),
    )
    _open_terminal(authed_page, base_url, sid)
    _open_compose_with_record(authed_page)
    record = authed_page.locator("#terminalComposeBar .composer-mic")
    idle_label = record.get_attribute("aria-label")

    record.click()
    expect(record).to_have_class(re.compile(r"\barming\b"))
    expect(record).to_have_attribute("aria-label", "Starting…")
    expect(record).to_have_attribute("aria-busy", "true")
    expect(record.locator('use[href="#i-hourglass"]')).to_have_count(1)
    # More taps while arming change nothing and start nothing.
    record.click()
    record.click()
    expect(record).to_have_class(re.compile(r"\barming\b"))
    authed_page.evaluate("() => window.__gumRelease()")
    expect(record).to_have_class(re.compile(r"\brecording\b"))
    expect(record).not_to_have_class(re.compile(r"\barming\b"))
    expect(record).not_to_have_attribute("aria-busy", "true")
    assert authed_page.evaluate("() => [window.__gumCalls, window.__recorderStarts]") == [1, 1]
    record.click()  # stop
    expect(record).not_to_have_class(re.compile(r"\brecording\b"))

    # A failed start: pending, then idle again with the error toast.
    authed_page.evaluate("() => { window.__gumDeny = true; }")
    record.click()
    expect(record).to_have_class(re.compile(r"\barming\b"))
    authed_page.evaluate("() => window.__gumRelease()")
    expect(authed_page.locator("#toast")).to_contain_text("Microphone unavailable")
    expect(record).not_to_have_class(re.compile(r"\b(arming|recording)\b"))
    expect(record).to_have_attribute("aria-label", idle_label or "")
    expect(record.locator('use[href="#i-mic"]')).to_have_count(1)


def _mock_dictation_with_held_finish(authed_page: Page) -> dict:
    """Mock the dictation session routes, holding /finish open; returns the dict that captures its route."""
    authed_page.add_init_script(_MEDIA_MOCK)
    authed_page.route(
        "**/api/transcribe/sessions",
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='{"session_id": "vt-1"}',
        ),
    )
    # EventSource auto-reconnects once this single-chunk response completes.
    # Fulfilling only the first hit and leaving reconnects pending (never
    # resolved) keeps a stray reconnect from re-delivering the same partial
    # and re-populating the textarea while /finish is deliberately held open
    # below — which would mask the very race this test exists to catch.
    _events_calls = {"n": 0}

    def _events_route(route):
        _events_calls["n"] += 1
        if _events_calls["n"] == 1:
            route.fulfill(
                status=200, content_type="text/event-stream",
                body='event: partial\ndata: {"version":1,"transcript":"%s"}\n\n' % _PARTIAL,
            )

    authed_page.route("**/api/transcribe/sessions/vt-1/events*", _events_route)
    authed_page.route(
        "**/api/transcribe/sessions/vt-1/chunk",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"raw_bytes": 9}',
        ),
    )
    # Held open (never fulfilled inside the handler) so the test controls
    # exactly when the finalize round trip resolves — a fixed sleep can't
    # reliably outlast Playwright's own route-dispatch latency.
    held_finish = {}
    authed_page.route(
        "**/api/transcribe/sessions/vt-1/finish",
        lambda route: held_finish.__setitem__("route", route),
    )
    return held_finish


def test_send_refuses_while_dictation_still_finishing(
    authed_page: Page,
    base_url: str,
    launched_pty_session: str,
    wait_for_session_log,
) -> None:
    """➤ Send is a no-op while a stopped dictation is still finalizing (#489).

    finishStreaming() awaits /finish before settling the canonical
    transcript into the tracked ``[_dictStart, _dictStart+_dictLen)`` span.
    Before this fix, a Send tapped in that window read+submitted the stale
    partial and cleared the textarea; the late ``renderDictation()`` call
    then wrote the final transcript into the (now emptied) span via
    ``setRangeText``, which clamps to offset 0 on a shorter string — so the
    final transcript landed unsent in an already-"sent" box instead of Send
    ever seeing it. A long dictation widens the finalize round trip, giving
    this a real window to bite — reproduced here by holding the mocked
    ``/finish`` response open until the test explicitly resolves it.
    """
    sid = launched_pty_session
    held_finish = _mock_dictation_with_held_finish(authed_page)

    _open_terminal(authed_page, base_url, sid)
    _open_compose_with_record(authed_page)

    record = authed_page.locator("#terminalComposeBar .composer-mic")
    record.click()
    expect(authed_page.locator("#terminalComposeBar .composer-input")).to_have_value(
        re.compile(re.escape(_PARTIAL)), timeout=10_000
    )
    record.click()  # stop -> finishStreaming() begins; /finish is held pending

    # wait_for_timeout, not time.sleep: route handlers only run while
    # Playwright pumps events. /finish now waits for the last chunk upload
    # (#1234), whose handler must run first; it used to fire at once, inside
    # the click, which is the race #1234 fixed.
    for _ in range(100):
        if "route" in held_finish:
            break
        authed_page.wait_for_timeout(50)
    assert "route" in held_finish, "finishStreaming() never called /finish"

    # Tap Send while the finalize is still in flight.
    authed_page.locator("#terminalComposeBar .composer-send").click()

    # The refused Send must not have touched the textarea — it should still
    # hold the pre-finalize partial, unchanged, not cleared out from under
    # the in-flight render.
    expect(authed_page.locator("#terminalComposeBar .composer-input")).to_have_value(
        re.compile(re.escape(_PARTIAL))
    )

    # Resolve the finalize round trip; the canonical transcript settles in.
    held_finish["route"].fulfill(
        status=200, content_type="application/json",
        body='{"transcript": "%s", "language": "en"}' % _FINAL,
    )
    expect(authed_page.locator("#terminalComposeBar .composer-input")).to_have_value(
        _FINAL, timeout=10_000
    )

    # Dictation is idle now — Send works normally and reaches the real PTY.
    authed_page.locator("#terminalComposeBar .composer-send").click()
    expect(authed_page.locator("#terminalComposeBar .composer-input")).to_have_value("")
    assert wait_for_session_log(authed_page, sid, _FINAL), (
        "the settled transcript never reached the live PTY session"
    )


def test_leaving_terminal_mid_recording_releases_mic(
    authed_page: Page, base_url: str, launched_pty_session: str, browser_name: str
) -> None:
    """open terminal -> open compose -> tap mic -> Back must force-stop the
    recording and release the app-wide dictation mutex (issue #755).

    Before the fix, ``resetComposeBar()`` (run by ``stashActiveTerminal()``,
    which the Back button and a tab switch both call) never called
    ``composeDictation.stop()``/``dispose()`` — only closing the compose bar
    via its (since removed, #980) toggle did. So the mic stayed live and ``_activeInstance``
    stayed held indefinitely, refusing every other mic in the app until the
    user navigated back into the terminal and explicitly tapped stop.
    """
    _skip_unless_phone(browser_name)
    sid = launched_pty_session
    authed_page.add_init_script(_LEAK_MEDIA_MOCK)
    # Streamed-session create is deliberately never resolved — the leak
    # reproduces from MediaRecorder/getUserMedia state alone, before any
    # transcribe call would ever complete; no live voice-transcriber needed.
    authed_page.route(
        "**/api/transcribe/sessions",
        lambda route: route.fulfill(status=503, body="nope"),
    )
    authed_page.goto(base_url, wait_until="domcontentloaded")
    expect(authed_page.locator("#buildReadout")).to_contain_text(
        "Build:", timeout=BUILD_READOUT_MS
    )

    row = authed_page.locator(
        f'#sessionsList li.session-item[data-session-id="{sid}"]'
    )
    expect(row).to_be_visible(timeout=8_000)
    open_session_row(authed_page, row, "terminal")

    _open_compose_with_record(authed_page)
    record = authed_page.locator("#terminalComposeBar .composer-mic")
    record.click()
    expect(record).to_have_class(re.compile(r"\brecording\b"))

    # Leave via Back — never via toggling the record button. That's the
    # exact path resetComposeBar() used to miss.
    authed_page.locator("#terminalBack").click()
    expect(authed_page.locator("#terminalOverlay")).to_be_hidden(timeout=10_000)

    # The mic track was force-released, not left live.
    authed_page.wait_for_function(
        "() => window.__micTracksStopped >= 1", timeout=5_000
    )

    # Dictate again on the same (mounted-once, shared-across-terminals)
    # composer — no reload, so this is the same dictation instance and the
    # same `_activeInstance` mutex as above. Directly re-showing the
    # composer (rather than reopening a terminal) keeps this assertion
    # scoped to the mic mutex, independent of the terminal-reopen UI flow. If the mutex
    # weren't released, this second recording would be silently refused
    # and the button would never gain the recording class.
    authed_page.evaluate("document.getElementById('terminalOverlay').hidden = false")
    authed_page.evaluate("document.getElementById('terminalComposeBar').hidden = false")
    force_mic_on(authed_page)
    record.click()
    expect(record).to_have_class(re.compile(r"\brecording\b"), timeout=5_000)


def test_a_tap_while_transcribing_cancels_and_a_fresh_take_works(
    authed_page: Page, base_url: str, launched_pty_session: str
) -> None:
    """A tap while the stopped take is still transcribing cancels it (#1413).

    A /finish that never answered left the mic ``disabled`` with its timer
    ticking for good: a disabled button takes no tap, so the only way out was
    closing the app. Now the button stays tappable and says it cancels; a tap
    aborts the request, puts the mic at rest with "Dictation cancelled" and
    keeps the partial already in the textarea. A tap while recording still
    means stop and transcribe, and the next take, on the same page, settles
    its transcript normally."""
    sid = launched_pty_session
    authed_page.add_init_script(_MEDIA_MOCK)
    authed_page.route(
        "**/api/transcribe/sessions",
        lambda route: route.fulfill(
            status=200, content_type="application/json",
            body='{"session_id": "vt-1"}',
        ),
    )
    # One partial on the first stream only: a reconnect left pending can't
    # re-deliver it after the cancel (as in the #489 test above).
    events = {"n": 0}

    def _events(route):
        events["n"] += 1
        if events["n"] == 1:
            route.fulfill(
                status=200, content_type="text/event-stream",
                body='event: partial\ndata: {"version":1,"transcript":"%s"}\n\n' % _PARTIAL,
            )

    authed_page.route("**/api/transcribe/sessions/vt-1/events*", _events)
    authed_page.route(
        "**/api/transcribe/sessions/vt-1/chunk",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"raw_bytes": 9}',
        ),
    )
    # The first /finish hangs (held, never answered); the second answers.
    finishes: list = []

    def _finish(route):
        finishes.append(route)
        if len(finishes) > 1:
            route.fulfill(
                status=200, content_type="application/json",
                body='{"transcript": "%s", "language": "en"}' % _FINAL,
            )

    authed_page.route("**/api/transcribe/sessions/vt-1/finish", _finish)
    _open_terminal(authed_page, base_url, sid)
    _open_compose_with_record(authed_page)
    record = authed_page.locator("#terminalComposeBar .composer-mic")
    box = authed_page.locator("#terminalComposeBar .composer-input")
    idle_label = record.get_attribute("aria-label")

    record.click()
    expect(record).to_have_class(re.compile(r"\brecording\b"))
    expect(box).to_have_value(re.compile(re.escape(_PARTIAL)), timeout=10_000)
    record.click()  # stop: still means stop and transcribe
    expect(record).not_to_have_class(re.compile(r"\brecording\b"))
    expect(record).to_have_attribute("aria-busy", "true")
    expect(record).to_have_attribute("aria-label", "Cancel dictation")
    expect(record).to_be_enabled()
    for _ in range(100):
        if finishes:
            break
        authed_page.wait_for_timeout(50)
    assert finishes, "the stop never reached /finish"

    record.click()  # cancel

    expect(authed_page.locator("#toast")).to_have_text("Dictation cancelled")
    expect(record).not_to_have_attribute("aria-busy", "true")
    expect(record).not_to_have_class(re.compile(r"\bworking\b"))
    expect(record).to_have_attribute("aria-label", idle_label or "")
    expect(record.locator('use[href="#i-mic"]')).to_have_count(1)
    # What was already dictated stays for the operator to keep or delete.
    expect(box).to_have_value(re.compile(re.escape(_PARTIAL)))

    # A fresh take on the same page settles normally.
    authed_page.evaluate(
        "() => { const t = document.querySelector('#terminalComposeBar .composer-input');"
        " t.value = ''; t.selectionStart = t.selectionEnd = 0; }"
    )
    record.click()
    expect(record).to_have_class(re.compile(r"\brecording\b"))
    record.click()
    expect(box).to_have_value(_FINAL, timeout=10_000)
    expect(authed_page.locator("#toast")).to_contain_text("Transcribed")
    expect(record).not_to_have_attribute("aria-busy", "true")
    assert len(finishes) == 2

