/* The plan panel: Claude Code's plan picker answered from the terminal's own
 * screen (src/session_view/plan_picker.py) rather than from the transcript, below
 * the Chat transcript. The plan card itself, and every other decision card, are
 * transcript-decisions.js's.
 */

import { els } from '../state.js';
import { apiFailToast, jsonApi, sessionRoute, toast } from '../api.js';
import { renderMarkdown } from '../widgets/markdown.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { askOption } from './ask-option.js';
import { syncResumePicker } from './chat-resume.js';
import {
  SENT_REFRESH_MS,
  atBottom,
  liveAllowed,
  scheduleLive,
  view,
} from './session-transcript.js';
import { chatFieldFiles, currentDecisionId, isPlan, syncDecisionCards } from './transcript-decisions.js';
import { dictationMics, otherRow } from '../board/answer-item.js';
import { truncControl } from './transcript-render.js';
import { linkify, meta, pre } from './transcript-text.js';

// --- The plan panel: answering from the terminal's screen ---------
//
// The server reads the plan picker off the terminal (src/session_view/plan_picker.py):
// the session's PTY capture rendered at the PTY's own size. While it is up,
// the panel below the transcript shows the options exactly as the screen
// lists them, and a tap sends the digit and the label the reader saw. The
// server reads the screen again before typing and refuses (409) if that
// digit no longer carries that label, so a tap can never approve into a
// permission mode the reader didn't see. Full-control Claude sessions only:
// a detached one has no screen here, and its card says to use the console.
//
// Polled with the live tick, so it stops with it (overlay closed, phone
// locked, session gone).

// How long a sent answer keeps the panel locked while the screen still
// shows the same picker. Past it the keys evidently didn't take, and the
// panel offers the options again (the server re-checks every tap anyway).
const PICKER_SENT_HOLD_MS = 10000;

// The longest feedback the route takes (src/ask_user_question.py FREE_TEXT_MAX).
const FEEDBACK_MAX = 500;

// The feedback field's mic and paperclip. They end when the panel is rebuilt,
// locked by a send or cleared, so no take or upload outlives the field.
const feedbackMics = dictationMics();
let feedbackFiles = null;

function endFeedbackInputs() {
  feedbackMics.dispose();
  if (feedbackFiles) feedbackFiles.cancel();
  feedbackFiles = null;
}

export function pickerAllowed(s) {
  return !!s && String(s.agent || 'claude').toLowerCase() === 'claude' && s.kind !== 'remote';
}

// The pending plan card the transcript already shows, if any: the panel
// then leaves the plan out rather than showing it twice.
function pendingPlanShown() {
  const id = currentDecisionId();
  return !!id && (view.entries || []).some(function (e) { return isPlan(e) && e.call_id === id; });
}

export async function pollPicker() {
  if (!view || view.pickerBusy || !pickerAllowed(view.session) || !liveAllowed()) return;
  const target = view;
  target.pickerBusy = true;
  let body = null;
  try {
    body = await jsonApi(
      sessionRoute(target.session.session_id, '/plan-picker')
    );
  } catch (exc) {
    // Quietly, like a failed live tick: the next one asks again. Until a
    // read succeeds nothing is confirmed, so nothing is offered.
    body = null;
  }
  target.pickerBusy = false;
  if (view !== target) return;
  applyPicker(body && body.showing ? body : null);
  // The same read says whether the /resume picker is up. A failed
  // read says nothing, so it leaves the resume card as it is.
  if (body) syncResumePicker(!!body.resume_picker);
}

function applyPicker(p) {
  const box = els.transcriptPlanLive;
  if (!box || !view) return;
  view.picker = p;
  const sig = p ? JSON.stringify([p.options, p.cursor, p.answerable, p.plan]) : '';
  const held = view.pickerSent && Date.now() - view.pickerSent < PICKER_SENT_HOLD_MS;
  if (sig === view.pickerSig && (held || !view.pickerSent)) {
    syncDecisionCards();
    return;
  }
  view.pickerSig = sig;
  view.pickerSent = null;
  const stick = atBottom();
  endFeedbackInputs();
  box.innerHTML = '';
  box.hidden = !p;
  if (p) box.appendChild(renderPicker(p));
  syncDecisionCards();
  if (stick) els.transcriptBody.scrollTop = els.transcriptBody.scrollHeight;
}

export function clearPicker() {
  endFeedbackInputs();
  const box = els.transcriptPlanLive;
  if (box) {
    box.innerHTML = '';
    box.hidden = true;
  }
}

function renderPicker(p) {
  const card = document.createElement('div');
  card.className = 'tr-ask tr-plan tr-plan-live-card';
  card.dataset.surface = 'chat.plan-panel';
  const head = document.createElement('div');
  head.className = 'tr-ask-head';
  head.innerHTML = icon('file-text');
  head.appendChild(meta('Plan waiting for your answer', null));
  card.appendChild(head);
  if (p.plan && !pendingPlanShown()) {
    if (p.plan_source === 'file') {
      const body = document.createElement('div');
      body.className = 'tr-md tr-plan-body';
      body.innerHTML = renderMarkdown(p.plan);
      linkify(body);
      card.appendChild(body);
    } else {
      // As the terminal shows it: wrapped to the terminal's width.
      const body = pre(p.plan, false);
      body.classList.add('tr-plan-body');
      card.appendChild(body);
    }
    if (p.plan_truncated) card.appendChild(truncControl());
  }
  const list = document.createElement('div');
  list.className = 'tr-ask-options';
  list.setAttribute('role', 'group');
  list.setAttribute('aria-label', 'Answer the plan');
  p.options.forEach(function (o) {
    if (o.kind === 'feedback') {
      list.appendChild(renderPickerFeedback(p, o));
      return;
    }
    const b = askOption({
      n: o.n, label: o.label, track: 'chat.plan-option',
      onTap: function () { sendPlanAnswer(o, null); },
    });
    b.dataset.n = String(o.n);
    b.disabled = !(p.answerable && o.kind === 'approve');
    list.appendChild(b);
  });
  card.appendChild(list);
  const status = document.createElement('p');
  status.className = 'tr-ask-status';
  status.setAttribute('role', 'status');
  status.textContent = p.answerable
    ? 'Read from the terminal just now. A tap sends that answer to Claude.'
    : 'The terminal is in the middle of an answer: finish it there.';
  card.appendChild(status);
  return card;
}

// "Tell Claude what to change": its number and label like the others, and
// the feedback typed here rather than on the terminal.
function renderPickerFeedback(p, o) {
  const sec = document.createElement('div');
  sec.className = 'tr-plan-feedback-row';
  const row = document.createElement('div');
  row.className = 'tr-ask-opt';
  const num = document.createElement('span');
  num.className = 'tr-ask-num';
  num.textContent = String(o.n);
  const label = document.createElement('span');
  label.className = 'tr-ask-label';
  label.textContent = o.label;
  row.appendChild(num);
  row.appendChild(label);
  sec.appendChild(row);
  const send = document.createElement('button');
  send.dataset.track = 'chat.plan-send-back';
  send.type = 'button';
  send.className = 'button-tint tr-ask-send';
  send.textContent = 'Send back';
  send.disabled = true;
  // The Board answer sheet's Other row: text, mic, paperclip, then Send back.
  const files = chatFieldFiles('the plan feedback');
  feedbackFiles = files;
  const sendable = function (text) {
    return p.answerable && !!text.trim() && text.trim().length <= FEEDBACK_MAX;
  };
  const other = otherRow({
    value: '',
    placeholder: 'What should change?',
    ariaLabel: o.label,
    mic: feedbackMics.mic,
    files: files,
    trailing: send,
    maxLength: FEEDBACK_MAX,
    onInput: function (field) { send.disabled = !sendable(field.value); },
  });
  const input = other.input;
  if (!p.answerable) other.row.querySelectorAll('button, input').forEach(function (n) { n.disabled = true; });
  const go = function () {
    if (!sendable(input.value)) return;
    if (feedbackMics.isBusy()) {
      toast('Still transcribing — wait for the transcript, then send', 'error', { icon: 'mic' });
      return;
    }
    if (files.busy()) {
      toast('Still uploading — wait for the files, then send', 'error', { icon: 'paperclip' });
      return;
    }
    sendPlanAnswer(o, input.value.trim());
  };
  input.addEventListener('keydown', function (ev) {
    if (ev.key === 'Enter' && input.value.trim()) {
      ev.preventDefault();
      go();
    }
  });
  send.addEventListener('click', go);
  sec.appendChild(other.row);
  sec.appendChild(other.count);
  sec.appendChild(files.extra);
  return sec;
}

function lockPicker(text) {
  const box = els.transcriptPlanLive;
  if (!box) return;
  endFeedbackInputs();
  box.querySelectorAll('button, input').forEach(function (el) { el.disabled = true; });
  const status = box.querySelector('.tr-ask-status');
  if (status) status.textContent = text;
}

async function sendPlanAnswer(o, feedback) {
  if (!view || !view.picker || view.pickerSent) return;
  const target = view;
  target.pickerSent = Date.now();
  lockPicker('Sending…');
  try {
    await terminalJsonApi(
      sessionRoute(target.session.session_id, '/plan-answer'),
      { method: 'POST', body: { option: o.n, label: o.label, feedback: feedback } }
    );
  } catch (exc) {
    if (view !== target) return;
    if (exc && exc.status === 502 && /partly sent/.test(exc.message || '')) {
      // Some keys went in: the picker is mid-answer, so no retry is offered
      // until the screen changes. The message says where to look.
      lockPicker(exc.message);
      toast(exc.message, 'error');
      return;
    }
    if (exc && exc.status === 409) toast(exc.message || 'The plan is no longer waiting', 'error');
    else apiFailToast('Answer failed', exc);
    // Nothing was typed: re-render from a fresh read of the screen.
    target.pickerSent = null;
    target.pickerSig = null;
    pollPicker();
    return;
  }
  toast('Answer sent to the terminal', 'good', { icon: 'send-horizontal' });
  if (view !== target) return;
  lockPicker(feedback ? 'Sent back: waiting for Claude to revise the plan' : 'Sent: waiting for Claude');
  window.clearTimeout(target.refreshTimer);
  target.refreshTimer = window.setTimeout(function () {
    if (view === target) scheduleLive(0);
  }, SENT_REFRESH_MS);
}
