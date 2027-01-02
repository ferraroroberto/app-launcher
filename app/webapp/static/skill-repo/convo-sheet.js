/* One conversation's sheet and what can be done to it.
 *
 * The sheet shows its name, "skill · when · N messages · agent and model", a
 * line while a session holds it, the summary, and Resume as the one primary.
 * Every other action is in the header's kebab (convo-menu.js), which
 * the row's own kebab shares; the actions themselves live here. Opened from a
 * row and from a ?convo= link; the reader, a raw capture, the rename and the
 * confirms all stack over it. On the wide layout it is the pane beside the
 * list instead (convo-pane.js).
 */

import { els, state } from '../state.js';
import { apiFailToast, jsonApi, toast, writeClipboard } from '../api.js';
import { applyLaunchSizePayload } from '../shared/launch-size.js';
import { fitTitle, nameLabel } from '../shared/format.js';
import { handleLaunchResponse } from '../terminal/terminal.js';
import { SensitiveOutcome, runSensitiveAction } from '../shared/sensitive-action.js';
import { usage } from '../shell/usage.js';
import { confirmDialog } from '../widgets/confirm-dialog.js';
import { closeConvoViewer } from './skill-repo-viewer.js';
import {
  launchDetached, lifeOsModel, modelTag, refreshAfterLogChange, resumedModelTag, wireSheet,
} from './skill-repo.js';
import {
  ownModelLabel, pickedModelLabel, resetConvoModel, resumeModelFields, showConvoModel,
} from './skill-repo-convo-model.js';
import { askName, closeDoc, loadFile, RENAME_TITLE_SHEET } from './skill-repo-content.js';
import { clearConvoSelection, liveMark, liveState, selectConvo } from './convo-list.js';
import { isDocked, resetPane, showSheet, wirePane } from './convo-pane.js';
import { attachSheetMenu, closeSheetMenu } from './convo-menu.js';
import { convoId, convoName, convoSummary, convoWhen } from './convo-text.js';
import { refreshLiveMarks, rerenderConvos } from './skill-repo-convos.js';
import { refreshLiveNow } from './live-now.js';
import { fetchSessions, stopSession } from '../sessions/sessions.js';
import { syncFailed } from './title-sync.js';
import { isWideLayout } from '../shell/layout.js';

// The conversation the sheet shows, or null while it is closed.
let sheetRow = null;

// Resume reattaches the stored session on the conversation's own model unless
// "Resume on" picked another, so the toolbar's provider does not have to
// match it: there is no "select a Claude model" lockout.
export function canResume(r) {
  return !!(r.resumable && r.skill);
}

// The sessions a running conversation's Stop ends. Empty for any other state,
// which keeps Resume.
export function stopTargets(r) {
  return liveState(r) === 'running' ? (r.live_sessions || []) : [];
}

export function stopConversation(r) {
  return stopSessionIds(stopTargets(r));
}

// Quit them the way the Code tab does. The full records are read first: the
// chief and Telegram guards are decided from a session's name and label.
export async function stopSessionIds(ids) {
  if (!(await fetchSessions.fresh())) {
    toast('Quit failed: couldn’t read the session list', 'error');
    return;
  }
  const found = (state.sessions || []).filter(function (s) {
    return ids.indexOf(s.session_id) !== -1;
  });
  if (!found.length) toast('That session has already ended', 'good');
  for (const session of found) {
    if (!(await stopSession(session))) return;
  }
  // The host takes a moment to end it, as the Code tab's own list allows.
  setTimeout(function () {
    refreshLiveNow();
    refreshLiveMarks();
  }, 1500);
}

// The harness a "Continue in …" would hand off to: the toolbar's, when it
// is not the conversation's own and the capture can seed one. '' when no
// handoff applies.
export function handoffTarget(r) {
  const target = lifeOsModel().split(':')[0];
  if (!r.handoff_available || !r.skill || target === r.agent) return '';
  if (target === 'codex') return 'Codex';
  if (target === 'claude') return 'Claude';
  return '';
}

function convoSheetMeta(r) {
  const turns = Number(r.turns) || 0;
  const pick = pickedModelLabel(r);
  return [
    r.skill,
    convoWhen(r.last_interaction || r.date),
    turns ? turns + (turns === 1 ? ' message' : ' messages') : '',
    r.agent ? [nameLabel(r.agent), ownModelLabel(r)].filter(Boolean).join(' ') : '',
    // A pick is for this resume only and shows nowhere else once the menu closes.
    pick ? 'resumes on ' + pick : '',
  ].filter(Boolean).join(' · ');
}

// The line under the meta while a session holds the conversation, or while
// that could not be checked; nothing when none does.
const LIVE_LINE = {
  running: 'Running in a session now',
  waiting: 'Waiting for you in a session',
  unknown: 'Couldn’t check for a running session',
};

function paintLiveLine(r) {
  const line = els.lifeOsConvoSheetLive;
  const state = liveState(r);
  line.hidden = state === 'none';
  line.dataset.live = state;
  line.replaceChildren();
  if (line.hidden) return;
  const mark = liveMark(r);
  // The words beside it say the same thing.
  mark.removeAttribute('role');
  mark.removeAttribute('aria-label');
  mark.setAttribute('aria-hidden', 'true');
  line.append(mark, LIVE_LINE[state]);
}

function fillConvoSheet() {
  const r = sheetRow;
  if (!r) return;
  els.lifeOsConvoSheetTitle.textContent = convoName(r);
  els.lifeOsConvoSheetTitle.title = convoName(r);
  // The model read repaints this when it lands, so the meta comes after it.
  showConvoModel(r, fillConvoSheet);
  els.lifeOsConvoSheetMeta.textContent = convoSheetMeta(r);
  paintLiveLine(r);
  const summary = convoSummary(r);
  els.lifeOsConvoSheetSummary.textContent = summary;
  els.lifeOsConvoSheetSummary.hidden = !summary;
  // A Resume that cannot run stays, disabled, and the note says why: a
  // phone has no hover for a tooltip.
  const resumable = canResume(r);
  els.lifeOsConvoSheetResume.disabled = !resumable;
  els.lifeOsConvoSheetNote.textContent = resumeBlocked(r);
  els.lifeOsConvoSheetNote.hidden = resumable;
  attachSheetMenu(els.lifeOsConvoSheetMenu, r);
}

// Why Resume can't run, or '' when it can.
export function resumeBlocked(r) {
  return canResume(r) ? '' : (r.resume_reason || 'No stored session; readable only.');
}

export function openConvoSheet(r) {
  const d = els.lifeOsConvoSheet;
  if (!d) return;
  sheetRow = r;
  selectConvo(r);
  fillConvoSheet();
  showSheet(r, openCapture);
}

// A re-read of the list hands back new row objects. The one the sheet shows
// keeps its identity (a model pick hangs on it) and takes the new fields.
export function adoptShownRow(rows) {
  if (!sheetRow) return rows;
  const id = convoId(sheetRow);
  return rows.map(function (r) {
    if (r === sheetRow || convoId(r) !== id) return r;
    Object.keys(sheetRow).forEach(function (k) { delete sheetRow[k]; });
    return Object.assign(sheetRow, r);
  });
}

// The pane stays beside a list that changes, so it is repainted with it.
export function repaintDockedSheet() {
  if (isDocked()) fillConvoSheet();
}

function closeConvoSheet() {
  if (els.lifeOsConvoSheet && els.lifeOsConvoSheet.open) els.lifeOsConvoSheet.close();
}

// Everything a conversation stacked: the raw capture, the reader, the sheet.
function closeConvoLayers() {
  closeDoc();
  closeConvoViewer();
  closeConvoSheet();
}

// Called from skill-repo-content.js when a log file is deleted or renamed: if
// the open sheet is showing that exact capture, nothing is left for it (or
// anything stacked over it) to act on.
export function closeConvoLayersForPath(path) {
  if (sheetRow && sheetRow.path === path) closeConvoLayers();
}

// The launcher link that reopens one capture: main.js boot reads
// ?convo=<skill>/<file> and hands it to openConvoByLink. The skill id and the
// capture's filename, not its vault path — the server already resolves a
// file inside that skill's conversations/ folder.
function convoLinkUrl(r) {
  return window.location.origin + window.location.pathname + '?convo=' +
    encodeURIComponent(r.skill) + '/' + encodeURIComponent(r.file);
}

export function copyConvoLink(r) {
  // iOS only allows a clipboard write inside the tap gesture: the write
  // starts synchronously from the click handler, never after an await.
  writeClipboard(convoLinkUrl(r)).then(
    function () {
      toast('Launcher link copied (tailnet only)', 'good', { icon: 'link' });
    },
    function (exc) { apiFailToast('Copy link failed', exc); }
  );
}

// Rename one conversation as the owner sees it: a title kept beside the
// capture, shown in place of the digest topic. Empty clears it. The open
// conversation sheet takes the new name in place. An untitled conversation
// opens on its topic, cut to the title limit, as an editable starting point;
// saving that untouched writes nothing, since the name it would set is the one
// already shown.
export async function renameConversationTitle(r) {
  const current = r.title || '';
  const topic = r.topic || '';
  const prefill = current || fitTitle(topic, RENAME_TITLE_SHEET.maxLength);
  const typed = await askName(
    prefill, Object.assign({}, RENAME_TITLE_SHEET, { placeholder: topic })
  );
  if (typed === null) return;               // cancelled
  const title = typed.trim().replace(/\s+/g, ' ');
  if (title === current || (!current && title === prefill)) return;
  let reply;
  try {
    reply = await jsonApi(
      '/api/skill-repo/skills/' + encodeURIComponent(r.skill) +
        '/conversations?path=' + encodeURIComponent(r.path),
      {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: title }),
      }
    );
  } catch (exc) {
    apiFailToast('Rename failed', exc);
    return;
  }
  // The rename stands; an open session of this conversation that could not be
  // renamed with it says so rather than quietly keeping the old name.
  const sync = reply && reply.session_sync;
  if (syncFailed(sync)) {
    toast(sync.error, 'error', { icon: 'pencil' });
  } else {
    toast(title ? 'Renamed to ' + title : 'Name cleared', 'good', { icon: 'pencil' });
  }
  r.title = title;
  if (sheetRow === r) fillConvoSheet();
  await refreshAfterLogChange();
}

// Delete one conversation everywhere it lives: the capture, the
// Claude Code transcript it was captured from, and the indexes. One confirm
// that names the conversation and says what goes; a refusal (a conversation
// open in a running session, an unreachable session host) toasts the
// server's reason and changes nothing.
export async function deleteConversation(r) {
  const title = convoName(r);
  const ok = await confirmDialog({
    title: 'Delete “' + title + '”?',
    message: 'This removes the saved log, the Claude Code transcript it came ' +
      'from, and its index entries. It cannot be undone.',
    action: 'Delete',
  });
  if (!ok) return;
  try {
    await jsonApi(
      '/api/skill-repo/skills/' + encodeURIComponent(r.skill) +
        '/conversations?path=' + encodeURIComponent(r.path),
      { method: 'DELETE' }
    );
  } catch (exc) {
    apiFailToast('Delete failed', exc);
    return;
  }
  closeConvoLayers();
  toast('Deleted ' + title, 'good', { icon: 'trash-2' });
  await refreshAfterLogChange();
}

// Read one capture *raw* in the document sheet, over the sheet that asked —
// closing it comes straight back there.
export function openCapture(r) {
  loadFile({ path: r.path, name: r.file, category: 'conversations' });
}

// action 'resume' reattaches the stored session on its own model;
// 'handoff' starts a new conversation in the toolbar's harness, seeded from
// the capture, after a confirm.
export async function resumeConversation(r, action) {
  const mode = launchDetached() ? 'remote' : 'pty';
  const model = lifeOsModel();
  const payload = {
    mode: mode, model: model, action: action,
    capture: { path: r.path, revision: r.revision, agent: r.agent, sid: r.sid },
  };
  // A resume keeps the conversation's own model or takes the sheet's one-off pick;
  // the toolbar's model applies only to the new conversation a handoff starts.
  // One already open in a session answers with that session, never a copy.
  if (action === 'resume') Object.assign(payload, resumeModelFields(r), { open_if_running: true });
  if (action === 'handoff') {
    const scope = r.handoff_truncated ?
      'Only the first ' + (r.handoff_limit || 24000).toLocaleString() + ' characters will be included.' :
      'Only this selected capture will be included.';
    const ok = await confirmDialog({
      title: 'Start a new conversation in ' + nameLabel(model.split(':')[0]) + '?',
      message: scope + ' Source provenance is preserved. This does not resume ' +
        'or convert the original session. Memory and knowledge edits still ' +
        'require your approval.',
      action: 'Start new conversation',
      tone: 'primary',
    });
    if (!ok) return;
    payload.confirm_new = true;
  }
  if (mode !== 'remote') applyLaunchSizePayload(payload);
  const name = r.title || r.topic || r.skill;
  const handoff = action === 'handoff';
  // The sheet is a modal: the page's toast would sit under it, so the pending
  // and failure toasts ride the sheet's own.
  const sheetModal = !!(els.lifeOsConvoSheet && els.lifeOsConvoSheet.matches(':modal'));
  const verdict = await runSensitiveAction({
    key: 'convo-launch:' + r.path,
    pending: (handoff ? 'Starting a new conversation from ' : 'Resuming ') + name + '…',
    icon: handoff ? 'messages-square' : 'rotate-ccw',
    host: sheetModal ? els.lifeOsConvoToast : undefined,
    doneOnPage: true,
    run: function () {
      return jsonApi(
        '/api/skill-repo/skills/' + encodeURIComponent(r.skill) + '/conversations/launch',
        { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }
      );
    },
    done: function (body) {
      if (body.conversation_action === 'open') return 'Opened ' + name + ': already running';
      return (handoff ? 'Started new conversation from ' : 'Resumed ') + name +
        (handoff ? modelTag(model) : resumedModelTag(body)) +
        (body.handoff_truncated ? ' (selected context truncated)' : '') +
        (mode === 'remote' ? ' (detached)' : '');
    },
    failPrefix: handoff ? 'New conversation failed' : 'Resume failed',
    unconfirmed: (handoff ? 'Starting from ' : 'Resume of ') + name +
      ' not confirmed — check the session list before trying again.',
  });
  if (verdict.outcome !== SensitiveOutcome.DONE) return;
  // The terminal opens over the page, not in the top layer: the modal sheets
  // must go first. The docked pane is part of the page and keeps its place.
  if (isDocked()) {
    closeDoc();
    closeConvoViewer();
  } else {
    closeConvoLayers();
  }
  handleLaunchResponse(verdict.result.session);
  refreshLiveMarks();
}

// Pin or unpin one conversation above its skill's list. The server keeps it;
// the list regroups in place, with no refetch.
export async function toggleConvoPin(r) {
  const pinned = !r.pinned;
  try {
    await jsonApi(
      '/api/skill-repo/skills/' + encodeURIComponent(r.skill) + '/conversations/pin',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ file: r.file, pinned: pinned }),
      }
    );
  } catch (exc) {
    apiFailToast(pinned ? 'Could not pin' : 'Could not unpin', exc);
    return;
  }
  r.pinned = pinned;
  if (pinned) usage.track('life-os-convo.pin');
  toast(pinned ? 'Pinned to top' : 'Unpinned', 'good', { icon: 'pin' });
  if (sheetRow === r) fillConvoSheet();
  rerenderConvos();
}

export function wireConvoSheet() {
  const d = els.lifeOsConvoSheet;
  if (!d) return;
  wireSheet(d, [els.lifeOsConvoSheetClose], function () {
    // The close event is queued: a sheet reshown in its other form since
    // (convo-pane.js) has not closed.
    if (d.open) return;
    sheetRow = null;
    closeSheetMenu();
    resetConvoModel();
    resetPane();
    // Beside the list, the filled row means "shown in the pane".
    if (isWideLayout()) clearConvoSelection();
  });
  wirePane({
    row: function () { return sheetRow; },
    openRaw: openCapture,
    // A reader left open would sit under the modal sheet.
    onRehome: closeConvoViewer,
  });
  els.lifeOsConvoSheetResume.addEventListener('click', function () {
    if (sheetRow && canResume(sheetRow)) resumeConversation(sheetRow, 'resume');
  });
}
