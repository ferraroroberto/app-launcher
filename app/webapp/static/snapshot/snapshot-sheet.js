/* ⋮ → Download snapshot: the sheet that builds a session's one-file snapshot
 * and saves it on this device (snapshot-read.js reads, snapshot-page.js draws).
 *
 * Building takes several requests and iOS drops a download started after an
 * await, so the file is built first and Save snapshot hands it over inside
 * its own tap.
 */

import { els, state } from '../state.js';
import { AuthRequiredError, jsonApi, toast } from '../api.js';
import { setAsyncState } from '../widgets/async-state.js';
import { saveFile } from '../widgets/dom-utils.js';
import { formatBytes } from '../shared/format.js';
import { isChiefSession } from '../shared/session-kinds.js';
import { projectFolder, providerLinkNote, providerWebUrl, sessionTitle } from '../sessions/sessions.js';
import { automaticDefault } from '../chat/automatic-fold.js';
import { snapshotFileName } from './snapshot-model.js';
import { buildSnapshotHtml } from './snapshot-page.js';
import { SnapshotCancelled, readConversation } from './snapshot-read.js';

const WEB_NAMES = { claude: 'claude.ai', copilot: 'GitHub Copilot', antigravity: 'Antigravity' };

// Bumped by every open and close, so a build the reader left lands nowhere.
let run = 0;
let session = null;
let ready = null; // { name, html } once built

function when(value) {
  const d = new Date(value || '');
  return Number.isNaN(d.getTime())
    ? '' : d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}

// The list's row as it is now: the web link and model are written after
// launch. The row the menu was opened on stands in when it can't be read.
async function freshRow(s) {
  const body = await jsonApi('/api/claude-code/sessions').catch(function () { return null; });
  const row = body && (body.sessions || []).find(function (x) { return x.session_id === s.session_id; });
  return row ? Object.assign({}, s, row) : s;
}

function describe(row, entries, taken) {
  const agent = String(row.agent || 'claude').toLowerCase();
  const stamps = entries.map(function (e) { return e.timestamp; }).filter(Boolean);
  const known = (state.agents || []).find(function (a) { return a.id === agent; });
  return {
    agent: agent,
    title: sessionTitle(row),
    repo: projectFolder(row) || String(row.project || ''),
    agentName: known ? known.label : agent,
    model: String(row.model || ''),
    started: when(stamps[0] || row.started_at),
    ended: when(stamps[stamps.length - 1]),
    taken: when(taken),
    // The same address ⋮ Copy link falls back to: no token, tailnet-gated.
    launcherUrl: window.location.origin + window.location.pathname +
      '?session=' + encodeURIComponent(row.session_id),
    webUrl: /^https:/i.test(providerWebUrl(row)) ? providerWebUrl(row) : '',
    webName: WEB_NAMES[agent] || 'the web',
  };
}

// What the file is missing, said in the file and in the sheet alike.
function gaps(read, row) {
  const notes = [];
  const linkNote = providerLinkNote(row);
  if (linkNote) notes.push(linkNote + '.');
  if (read.cutMessages) {
    notes.push(read.cutMessages + (read.cutMessages === 1 ? ' long message is' : ' long messages are') + ' cut short.');
  }
  if (read.lostImages) {
    notes.push(read.lostImages + (read.lostImages === 1 ? ' image' : ' images') + ' could not be read.');
  }
  if (read.stale) notes.push('The newest messages may be missing: the launcher was busy.');
  return notes;
}

function countLine(entries) {
  const n = entries.filter(function (e) { return e.kind === 'user' || e.kind === 'assistant'; }).length;
  return n + (n === 1 ? ' message' : ' messages');
}

async function build() {
  const mine = ++run;
  const alive = function () { return mine === run; };
  const progress = function (message) {
    setAsyncState(els.snapshotState, 'loading', { message: message, glyph: 'hourglass' });
  };
  ready = null;
  els.snapshotSave.disabled = true;
  els.snapshotSummary.textContent = '';
  els.snapshotNotes.textContent = '';
  progress('Reading the conversation…');
  try {
    const row = await freshRow(session);
    const read = await readConversation(row.session_id, alive, progress);
    if (!alive()) return;
    if (!read.entries.length) {
      setAsyncState(els.snapshotState, 'empty', { message: 'Nothing in the transcript yet', glyph: 'messages-square' });
      return;
    }
    const taken = new Date();
    const meta = describe(row, read.entries, taken);
    const notes = gaps(read, row);
    const html = buildSnapshotHtml({
      meta: meta, notes: notes, entries: read.entries, toolErrors: read.toolErrors,
      agent: meta.agent,
      foldAutomatic: automaticDefault(row.session_id, isChiefSession(row)),
    });
    ready = { name: snapshotFileName(meta.repo, meta.title, taken), html: html };
    setAsyncState(els.snapshotState, 'ready');
    els.snapshotSummary.textContent = ready.name + ' · ' + countLine(read.entries) +
      ' · ' + formatBytes(new Blob([html]).size);
    els.snapshotNotes.textContent = notes.join(' ');
    els.snapshotSave.disabled = false;
  } catch (exc) {
    if (!alive() || exc instanceof SnapshotCancelled || exc instanceof AuthRequiredError) return;
    console.warn('snapshot failed', exc);
    setAsyncState(els.snapshotState, 'error', {
      message: 'Couldn’t build the snapshot: ' + ((exc && exc.message) || exc), retry: build,
    });
  }
}

export function openSnapshot(s) {
  if (!els.snapshotSheet || !s) return;
  session = s;
  if (!els.snapshotSheet.open) els.snapshotSheet.showModal();
  build();
}

export function wireSnapshot() {
  if (!els.snapshotSheet) return;
  els.snapshotClose.addEventListener('click', function () { els.snapshotSheet.close(); });
  els.snapshotSave.addEventListener('click', function () {
    if (!ready) return;
    saveFile(ready.name, ready.html);
    els.snapshotSheet.close();
    toast('Snapshot saved to this device', 'good', { icon: 'download' });
  });
  // Esc, the back gesture and both buttons end here.
  els.snapshotSheet.addEventListener('close', function () {
    run += 1;
    ready = null;
    session = null;
  });
}
