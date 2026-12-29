/* Life OS conversation viewer: one captured conversation, read-only,
 * chat-style.
 *
 * Opened by the conversation sheet's "Read the conversation", as a
 * tall sheet stacked over it: ✕, Escape and Done all come back to the sheet,
 * which holds every action (Resume, Rename, Copy link, Open raw, Delete).
 * An archived capture (skill-repo-convos.js) opens it straight from its row,
 * with Restore in Done's place.
 * On the wide layout the conversation sheet is a pane beside the list and
 * shows the same transcript inline, through the same mount (convo-pane.js).
 * The capture is parsed server-side (`/api/skill-repo/file/transcript`,
 * src/life_os/capture.py) into the entry shape the session overlay's Chat
 * pane already renders, and it is rendered by that pane's own renderer
 * (transcript-render.js): one transcript surface, two mounts,
 * and no dependency on the Chat pane's state. There
 * is no composer: this is a finished conversation, reopened through Resume if
 * it is to continue. The capture reader keeps speaker turns only, so there
 * are no tool-call groups to show, and the old "Show tool calls" toggle is
 * gone with the ⋮ menu that held it.
 */

import { els } from '../state.js';
import { jsonApi } from '../api.js';
import { openLinksOnThePc, renderEntries } from '../chat/transcript-render.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { mountScrollerPill } from '../composer/latest-pill.js';

// One transcript surface: the reader sheet's, and the wide layout's pane
// (convo-pane.js). `seq` drops a slow read that lands after the surface moved
// on to another conversation.
export function createTranscriptMount(parts) {
  const list = parts.list;
  const stateHost = parts.state;
  const scroller = parts.body;
  let seq = 0;

  // The canonical lifecycle block — glyph, one-line reason, at most one action
  // (design.md "Async data & feedback"): never a blank pane.
  function showState(glyph, message, action) {
    stateHost.innerHTML = '';
    stateHost.hidden = false;
    const g = document.createElement('div');
    g.innerHTML = icon(glyph);
    stateHost.appendChild(g);
    const text = document.createElement('div');
    text.textContent = message;
    stateHost.appendChild(text);
    if (action) {
      const btn = document.createElement('button');
      btn.dataset.track = 'life-os-convo-viewer.raw';
      btn.type = 'button';
      btn.className = 'button-ghost lifeos-viewer-raw';
      btn.textContent = action.text;
      btn.addEventListener('click', action.onTap);
      stateHost.appendChild(btn);
    }
  }

  function reset() {
    seq += 1;
    list.innerHTML = '';
    stateHost.hidden = true;
  }

  // `source` is { row, openRaw, url }: `openRaw(row)` is the fallback when the
  // capture can't be read (absent: no action), `url` reads it from elsewhere.
  async function load(source) {
    reset();
    const mine = seq;
    const row = source.row;
    const rawAction = source.openRaw
      ? { text: 'Open raw', onTap: function () { source.openRaw(row); } }
      : null;
    showState('hourglass', 'Reading conversation…');
    let body;
    try {
      body = await jsonApi(
        source.url || '/api/skill-repo/file/transcript?path=' + encodeURIComponent(row.path)
      );
    } catch (exc) {
      if (mine !== seq) return;
      showState('triangle-alert', exc && exc.status === 403
        ? 'Conversations are Tailscale-only (and passkey-gated). Open the ' +
          'launcher over your Tailscale URL on an enrolled device.'
        : 'Could not load this conversation.', rawAction);
      return;
    }
    if (mine !== seq) return;
    if (!body.available) {
      // Unparseable (no speaker turns): an honest state plus the raw file,
      // never an empty conversation.
      showState('file-text', 'This capture has no turns this view can read.', rawAction);
      return;
    }
    stateHost.hidden = true;
    // The capture's agent heads its turns, as the session's does in Chat.
    list.appendChild(
      renderEntries(body.entries || [], 'reported', null, body.agent || row.agent)
    );
    if (body.truncated) {
      const li = document.createElement('li');
      li.className = 'tr-trunc lifeos-viewer-trunc';
      li.textContent = 'This conversation is longer than the viewer reads; open it raw for the rest.';
      list.appendChild(li);
    }
    scroller.scrollTop = 0;
  }

  openLinksOnThePc(list);
  // Opening at the top (a finished conversation reads from its start), the
  // shared ↓ Latest pill shows whenever the end is off screen.
  mountScrollerPill(parts.latest, scroller);
  return { load: load, reset: reset, showState: showState };
}

// null while the reader sheet is closed, else { primary }.
let viewer = null;
let mount = null;

// `row` is one conversation (an index or search row); `openRaw(row)` opens
// its capture raw in the document sheet, the fallback when it can't be read.
// `opts.url` reads the transcript from elsewhere (an archived capture), and
// `opts.primary` ({ text, onTap(button) }) takes Done's place as the one
// full-width action.
export function openConvoViewer(row, openRaw, opts) {
  const d = els.lifeOsConvoViewer;
  if (!d) return;
  const o = opts || {};
  viewer = { primary: o.primary || null };
  els.lifeOsViewerDone.textContent = viewer.primary ? viewer.primary.text : 'Done';
  els.lifeOsViewerDone.disabled = false;
  els.lifeOsViewerTitle.textContent = row.title || row.topic || row.slug || row.file || 'Conversation';
  if (!d.open) d.showModal();
  mount.load({ row: row, openRaw: openRaw, url: o.url || '' });
}

export function closeConvoViewer() {
  const d = els.lifeOsConvoViewer;
  if (!d) return;
  if (d.open) d.close();
}

// Escape closes the dialog natively, so the reset lives on its close event.
function reset() {
  viewer = null;
  mount.reset();
}

export function wireConvoViewer() {
  const d = els.lifeOsConvoViewer;
  if (!d) return;
  mount = createTranscriptMount({
    list: els.lifeOsViewerList, state: els.lifeOsViewerState,
    body: els.lifeOsViewerBody, latest: els.lifeOsViewerLatest,
  });
  els.lifeOsViewerClose.addEventListener('click', closeConvoViewer);
  els.lifeOsViewerDone.addEventListener('click', function () {
    if (viewer && viewer.primary) viewer.primary.onTap(els.lifeOsViewerDone);
    else closeConvoViewer();
  });
  d.addEventListener('close', reset);
  // A tap on the backdrop lands on the <dialog> itself, outside the card.
  d.addEventListener('click', function (ev) {
    if (ev.target === d) closeConvoViewer();
  });
}
