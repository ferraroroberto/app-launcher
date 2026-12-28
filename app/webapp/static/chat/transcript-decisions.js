/* Chat pane decision cards (split out of session-transcript.js).
 *
 * The "the agent is asking the user something" moments: the question card
 * (Claude Code, Copilot, Antigravity) and the ExitPlanMode card. The plan
 * panel that answers a waiting plan from the terminal's own screen is
 * plan-panel.js's. session-transcript.js
 * owns paging and live refresh, and transcript-render.js the turn/run
 * rendering these cards sit beside; this module owns everything about
 * the cards themselves and their entry points are what transcript-render.js's
 * appendEntries and session-transcript.js's live-tick code call back into.
 *
 * `view` (the Chat pane's one open-session state, exported live from
 * session-transcript.js) is read and mutated here exactly as it always was —
 * this module never reassigns the binding itself, only `openChatPane`/
 * `closeChatPane` in session-transcript.js do that.
 */

import { els } from '../state.js';
import { apiFailToast, sessionRoute, toast } from '../api.js';
import { renderMarkdown } from '../widgets/markdown.js';
import { detachedSendRefused } from '../sessions/sessions.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { askOption } from './ask-option.js';
import { dictationMics, otherRow } from '../board/answer-item.js';
import { mountFieldFiles } from '../board/answer-files.js';
import { uploadSessionFile } from '../terminal/terminal-compose.js';
import { SENT_REFRESH_MS, scheduleLive, view } from './session-transcript.js';
import { truncControl } from './transcript-render.js';
import { tagKey, toolOutcomeNote } from './transcript-steps.js';
import { linkify, meta } from './transcript-text.js';

// --- AskUserQuestion card -----------------------------------------
//
// Claude Code's multiple-choice prompt renders as a card of its own, never
// folded into a tool-call run: it is the agent talking to the user, so it
// stays visible with tool calls hidden, like a turn. The server forwards the
// call's questions (and, once answered, `answers`: question → label, labels
// joined by ", " for a multi-select, or the typed text) — see
// src/ask_user_question.py.
//
// The card is interactive only in the Chat pane (`answering` passed to
// renderEntries), only for the question the terminal is showing — the oldest
// one of the current turn with no result (pendingDecisions) — and only
// while that holds at the moment of the tap. A later one of that turn says it
// is next, and goes live once the ones before it have their results. The server checks again before
// it types a key. Every other card, and every card the Life OS viewer
// renders, is history: no live control at all.

const ASK_NOT_WAITING = 'This question is no longer waiting for an answer';
// The longest typed answer the answer routes take (src/ask_user_question.py and
// src/session_view/copilot_ask.py FREE_TEXT_MAX, pinned equal).
const FREE_TEXT_MAX = 500;

// Each card's mics (board/answer-item.js dictationMics) and paperclips, by
// card: the Board answer sheet's, one of each per question. A live-refresh
// rebuild or a closed pane drops the card, and they go with it, so no
// recording or upload outlives the field it types into.
const inputs = new Map();

function cardInputs(li) {
  if (!inputs.has(li)) inputs.set(li, { mics: dictationMics(), files: [] });
  return inputs.get(li);
}

function cancelUploads(set) {
  set.files.forEach(function (f) { f.cancel(); });
}

// End the mics and uploads of every card no longer on the page: all of them
// once the pane has closed.
export function disposeQuestionInputs() {
  inputs.forEach(function (set, li) {
    if (li.isConnected) return;
    set.mics.dispose();
    cancelUploads(set);
    inputs.delete(li);
  });
}

// A chat answer field's paperclip. The agent's own picker takes only text, so
// a file goes in as its path, stored on the open session.
export function chatFieldFiles(label) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'icon-button tr-ask-attach';
  button.dataset.track = 'chat.ask-attach';
  const sid = view && view.session.session_id;
  return mountFieldFiles({
    button: button,
    label: label,
    upload: function (file, signal) { return uploadSessionFile(sid, file, signal); },
  });
}

// A dictated take can pass the field's typed limit, which stops keystrokes only.
function fits(text) {
  return text.length <= FREE_TEXT_MAX;
}

// Set a field's text from the card (a pick clears it, a draft restores it),
// keeping its count line in step.
function setInput(input, value) {
  if (!input || input.value === value) return;
  input.value = value;
  input._trRecount();
}

// The marker renderEntries takes from the Chat pane (and only from it).
export const CHAT_ANSWERING = { chat: true };

// Claude Code's AskUserQuestion, Antigravity's ask_question and Copilot's
// ask_user: the server gives all three the same `questions` shape
// (src/session_view/agy_question.py, src/session_view/copilot_ask.py).
export const QUESTION_TOOLS = ['AskUserQuestion', 'ask_question', 'ask_user'];

export function isQuestion(e) {
  return !!e && e.kind === 'tool_call' && QUESTION_TOOLS.indexOf(e.name) !== -1 && !e.sidechain &&
    Array.isArray(e.questions) && e.questions.length > 0;
}

// Antigravity's picker skips a question on Esc, so its card offers Skip;
// Claude Code's has no per-question skip.
function skippable(e) {
  return e.name === 'ask_question';
}

// The call's outcome: its paired result, or — when the call settled on an
// earlier tick than its result — a standalone tool_result carrying its id.
// null while nothing has come back.
function questionOutcome(e, entries) {
  if (e.result != null) {
    return { answers: e.answers || null, error: e.error === true };
  }
  const r = (entries || []).find(function (x) {
    return x.kind === 'tool_result' && x.tool_use_id && x.tool_use_id === e.call_id;
  });
  return r ? { answers: r.answers || null, error: r.error === true } : null;
}

// One question's answer out of the `answers` map. Keyed by question text;
// a lone question takes the lone value even if the texts drifted.
function answerFor(q, answers, total) {
  if (!answers) return null;
  if (Object.prototype.hasOwnProperty.call(answers, q.question)) return answers[q.question];
  const values = Object.keys(answers).map(function (k) { return answers[k]; });
  return total === 1 && values.length === 1 ? values[0] : null;
}

function labelPicked(q, answer, label) {
  if (answer == null) return false;
  if (!q.multiSelect) return answer === label;
  return (', ' + answer + ', ').indexOf(', ' + label + ', ') !== -1;
}

// What a multi-select answer holds beyond its option labels: the picker
// joins the ticked labels and the typed text with ", ".
function typedPart(q, answer) {
  let rest = ', ' + answer + ', ';
  q.options.forEach(function (opt) { rest = rest.split(', ' + opt.label + ', ').join(', '); });
  return rest.replace(/^(, )+|(, )+$/g, '').trim();
}

// One card per call. `answering` is the Chat pane's hook; without it (the
// Life OS viewer) the card never grows a live control.
export function renderQuestion(e, toolErrors, answering) {
  const li = document.createElement('li');
  li.className = 'tr-ask-item';
  li.dataset.surface = 'chat.question-card';
  li._trAsk = e;
  li._trAnswering = answering || null;
  if (e.call_id) li.dataset.callId = e.call_id;
  const card = document.createElement('div');
  card.className = 'tr-ask';
  tagKey(card, e, 'card');
  if (e.error === true) card.classList.add('tr-item-failed');
  const head = document.createElement('div');
  head.className = 'tr-ask-head';
  head.innerHTML = icon('messages-square');
  head.appendChild(meta('Agent asks', e.timestamp));
  if (e.error === true) {
    const chip = document.createElement('span');
    chip.className = 'tr-fail-chip';
    chip.textContent = 'failed';
    head.appendChild(chip);
  }
  card.appendChild(head);
  // A Copilot form of several fields asks one message above them all.
  if (e.ask_message) {
    const message = document.createElement('p');
    message.className = 'tr-ask-question';
    message.textContent = e.ask_message;
    card.appendChild(message);
  }
  const simple = e.questions.length === 1 && !e.questions[0].multiSelect;
  e.questions.forEach(function (q, qi) { card.appendChild(questionSection(li, q, qi, simple, skippable(e))); });
  const status = document.createElement('p');
  status.className = 'tr-ask-status';
  status.setAttribute('role', 'status');
  card.appendChild(status);
  if (!simple) {
    const submit = document.createElement('button');
    submit.dataset.track = 'chat.ask-submit';
    submit.type = 'button';
    submit.className = 'button-primary tr-ask-submit';
    submit.textContent = 'Submit answers';
    submit.hidden = true;
    submit.addEventListener('click', function () {
      const draft = askDraft(li);
      if (draftComplete(li._trAsk, draft)) submitAnswer(li, draft);
    });
    card.appendChild(submit);
  }
  const note = toolOutcomeNote(e, toolErrors);
  if (note) {
    const unknown = document.createElement('div');
    unknown.className = 'tr-outcome-unknown';
    unknown.textContent = note;
    card.appendChild(unknown);
  }
  li.appendChild(card);
  // A first paint from the entry alone, so a card is right even where
  // nothing ever calls syncDecisionCards() (the Life OS viewer).
  const out = questionOutcome(e, null);
  paintQuestion(li, out ? (out.answers ? 'answered' : 'closed') : 'history', out);
  return li;
}

// The answer row's own buttons, after its paperclip: Send on a lone
// single-choice question, Skip where the picker has one.
function addRowButtons(li, qi, row, simple, canSkip) {
  const other = row.row;
  const input = row.input;
  if (simple) {
    const send = document.createElement('button');
    send.dataset.track = 'chat.ask-send';
    send.type = 'button';
    send.className = 'button-tint tr-ask-send';
    send.textContent = 'Send';
    send.disabled = true;
    send.addEventListener('click', function () {
      const t = input.value.trim();
      if (t && fits(t)) submitAnswer(li, [{ text: t }]);
    });
    input.addEventListener('keydown', function (ev) {
      const t = input.value.trim();
      if (ev.key === 'Enter' && t) {
        ev.preventDefault();
        if (fits(t)) submitAnswer(li, [{ text: t }]);
      }
    });
    other.appendChild(send);
  }
  if (canSkip) {
    const skip = document.createElement('button');
    skip.dataset.track = 'chat.ask-skip';
    skip.type = 'button';
    skip.className = 'button-tint tr-ask-skip';
    skip.textContent = 'Skip';
    skip.addEventListener('click', function () { onSkipTap(li, qi); });
    other.appendChild(skip);
  }
}

// One question's section of the card: its header chip, text, options and
// the typed-answer row.
function questionSection(li, q, qi, simple, canSkip) {
  const sec = document.createElement('section');
  sec.className = 'tr-ask-q';
  sec.dataset.q = String(qi);
  if (q.header) {
    const chip = document.createElement('span');
    chip.className = 'tr-ask-header';
    chip.textContent = q.header;
    sec.appendChild(chip);
  }
  const text = document.createElement('p');
  text.className = 'tr-ask-question';
  text.textContent = q.question || '';
  sec.appendChild(text);
  if (q.multiSelect) {
    const hint = document.createElement('p');
    hint.className = 'tr-ask-hint';
    hint.textContent = 'Pick any number';
    sec.appendChild(hint);
  }
  const list = document.createElement('div');
  list.className = 'tr-ask-options';
  list.setAttribute('role', 'group');
  list.setAttribute('aria-label', q.header || q.question || 'Options');
  q.options.forEach(function (opt, oi) {
    const b = askOption({
      n: oi + 1, label: opt.label, description: opt.description, mark: true, track: 'chat.ask-option',
      recommended: opt.recommended === true,
      onTap: function () { onOptionTap(li, qi, oi + 1); },
    });
    b.dataset.n = String(oi + 1);
    b.disabled = true;
    list.appendChild(b);
  });
  sec.appendChild(list);
  // "Type something": on a multi-select it joins the ticked options
  // (keystrokes in src/ask_user_question.py). The row is the Board answer
  // sheet's, one mic and paperclip per question, each writing its own field.
  const set = cardInputs(li);
  const files = chatFieldFiles(q.question || 'the question');
  set.files.push(files);
  const row = otherRow({
    value: '',
    placeholder: 'Or type an answer',
    ariaLabel: 'Type an answer to: ' + (q.question || 'the question'),
    mic: set.mics.mic,
    files: files,
    maxLength: FREE_TEXT_MAX,
    onInput: function (field) { onTextInput(li, qi, field.value); },
  });
  const other = row.row;
  const input = row.input;
  input._trRecount = row.recount;
  other.hidden = true;
  addRowButtons(li, qi, row, simple, canSkip);
  sec.appendChild(other);
  sec.appendChild(row.count);
  files.extra.hidden = true;
  sec.appendChild(files.extra);
  const typed = document.createElement('p');
  typed.className = 'tr-ask-typed';
  typed.hidden = true;
  sec.appendChild(typed);
  return sec;
}

// The live card's in-progress picks, one slot per question, kept on the
// view so a live-refresh rebuild of the card doesn't drop them.
function askDraft(li) {
  const e = li._trAsk;
  if (!view) return [];
  view.askDrafts = view.askDrafts || {};
  if (!view.askDrafts[e.call_id]) {
    view.askDrafts[e.call_id] = e.questions.map(function () { return null; });
  }
  return view.askDrafts[e.call_id];
}

function draftComplete(e, draft) {
  return e.questions.every(function (q, i) {
    const a = draft[i];
    if (!a) return false;
    if (a.skip) return true;
    if (a.text && !fits(a.text.trim())) return false;
    if (q.multiSelect) return (a.options || []).length > 0 || !!(a.text && a.text.trim());
    return a.option != null || !!(a.text && a.text.trim());
  });
}

function onOptionTap(li, qi, n) {
  if (li.dataset.mode !== 'live') return;
  const e = li._trAsk;
  if (e.questions.length === 1 && !e.questions[0].multiSelect) {
    submitAnswer(li, [{ option: n }]);
    return;
  }
  const draft = askDraft(li);
  if (e.questions[qi].multiSelect) {
    const picks = (draft[qi] && draft[qi].options) ? draft[qi].options.slice() : [];
    const at = picks.indexOf(n);
    if (at === -1) picks.push(n);
    else picks.splice(at, 1);
    draft[qi] = multiDraft(picks, draft[qi] && draft[qi].text);
  } else {
    draft[qi] = { option: n };
    setInput(li.querySelector('.tr-ask-q[data-q="' + qi + '"] .tr-ask-input'), '');
  }
  paintDraft(li);
}

// Skip one question (Esc in Antigravity's picker). A lone single-select
// question sends at once, like an option tap; otherwise it toggles.
function onSkipTap(li, qi) {
  if (li.dataset.mode !== 'live') return;
  const e = li._trAsk;
  if (e.questions.length === 1 && !e.questions[0].multiSelect) {
    submitAnswer(li, [{ skip: true }]);
    return;
  }
  const draft = askDraft(li);
  draft[qi] = draft[qi] && draft[qi].skip ? null : { skip: true };
  if (draft[qi]) setInput(li.querySelector('.tr-ask-q[data-q="' + qi + '"] .tr-ask-input'), '');
  paintDraft(li);
}

function onTextInput(li, qi, value) {
  if (li.dataset.mode !== 'live') return;
  const e = li._trAsk;
  const send = li.querySelector('.tr-ask-send');
  if (send) send.disabled = !value.trim() || !fits(value.trim());
  if (e.questions.length === 1 && !e.questions[0].multiSelect) return;
  const draft = askDraft(li);
  if (e.questions[qi].multiSelect) {
    draft[qi] = multiDraft((draft[qi] && draft[qi].options) || [], value);
  } else if (value.trim()) draft[qi] = { text: value };
  else if (draft[qi] && draft[qi].text != null) draft[qi] = null;
  paintDraft(li);
}

// A multi-select's answer: ticked options and typed text side by side, as
// the terminal picker takes them. Blank text is no text, so ticks alone send
// options only; null when there is neither.
function multiDraft(picks, text) {
  const a = {};
  if (picks.length) a.options = picks;
  if (text && text.trim()) a.text = text;
  return (a.options || a.text) ? a : null;
}

// Reflect the draft on a live card: pressed options, typed text, Submit.
function paintDraft(li) {
  const e = li._trAsk;
  if (e.questions.length === 1 && !e.questions[0].multiSelect) {
    // A tap sends, so there is no draft — only Send follows the text field.
    const input = li.querySelector('.tr-ask-input');
    const send = li.querySelector('.tr-ask-send');
    const t = input ? input.value.trim() : '';
    if (send) send.disabled = !t || !fits(t);
    return;
  }
  const draft = askDraft(li);
  e.questions.forEach(function (q, qi) {
    const a = draft[qi];
    li.querySelectorAll('.tr-ask-q[data-q="' + qi + '"] .tr-ask-opt').forEach(function (b) {
      const n = Number(b.dataset.n);
      const on = !!a && (q.multiSelect ? (a.options || []).indexOf(n) !== -1 : a.option === n);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    const skip = li.querySelector('.tr-ask-q[data-q="' + qi + '"] .tr-ask-skip');
    if (skip) skip.setAttribute('aria-pressed', a && a.skip ? 'true' : 'false');
    if (a && a.text != null) setInput(li.querySelector('.tr-ask-q[data-q="' + qi + '"] .tr-ask-input'), a.text);
  });
  const submit = li.querySelector('.tr-ask-submit');
  if (submit) submit.disabled = !draftComplete(e, draft);
}

const ASK_STATUS = {
  live: '',
  sent: 'Answer sent: waiting for the agent to take it',
  closed: 'Not answered: the question was dismissed',
  stale: ASK_NOT_WAITING,
  next: 'Next: answer the question above first',
  unordered: 'Several questions are waiting: answer them in the terminal',
  history: 'No answer recorded here',
  console: 'Answer it in the PC console: sending is off for this agent',
};

// Put one card into `mode`. Idempotent per mode, so the live tick can call
// it on every card without disturbing a half-made pick.
function paintQuestion(li, mode, out, statusText) {
  if (li.dataset.mode === mode && !statusText) return;
  li.dataset.mode = mode;
  const e = li._trAsk;
  const live = mode === 'live';
  const simple = e.questions.length === 1 && !e.questions[0].multiSelect;
  const answers = out && out.answers;
  e.questions.forEach(function (q, qi) {
    const sec = li.querySelector('.tr-ask-q[data-q="' + qi + '"]');
    const answer = answerFor(q, answers, e.questions.length);
    let matched = false;
    sec.querySelectorAll('.tr-ask-opt').forEach(function (b) {
      b.disabled = !live;
      const picked = mode === 'answered' && labelPicked(q, answer, q.options[Number(b.dataset.n) - 1].label);
      matched = matched || picked;
      b.classList.toggle('tr-ask-opt--picked', picked);
      // Toggle semantics only where a tap selects rather than sends.
      if (live && !simple) b.setAttribute('aria-pressed', 'false');
      else b.removeAttribute('aria-pressed');
    });
    const other = sec.querySelector('.tr-ask-other');
    if (other) other.hidden = !live;
    const extra = sec.querySelector('.tr-ask-files-wrap');
    if (extra) extra.hidden = !live;
    const count = sec.querySelector('.tr-ask-count');
    if (count) count.hidden = !live || !count.textContent;
    const typed = sec.querySelector('.tr-ask-typed');
    const freeText = mode === 'answered' && answer
      ? (q.multiSelect ? typedPart(q, answer) : (matched ? '' : answer)) : '';
    // A skipped question has no answer line of its own.
    const skipped = mode === 'answered' && answer == null && skippable(e);
    typed.hidden = !freeText && !skipped;
    typed.textContent = freeText ? 'Typed answer: “' + freeText + '”' : (skipped ? 'Skipped' : '');
  });
  const submit = li.querySelector('.tr-ask-submit');
  if (submit) submit.hidden = !live;
  const status = li.querySelector('.tr-ask-status');
  let text = statusText != null ? statusText : ASK_STATUS[mode];
  if (mode === 'answered') text = 'Answered';
  if (live) text = simple ? 'Tap an answer to send it to the agent' : 'Pick an answer for each question, then submit';
  status.textContent = text || '';
  // A question no longer taking answers stops its recording and uploads; its
  // controls stay for a refused send that puts the card back to live.
  if (!live && inputs.has(li)) {
    inputs.get(li).mics.stop();
    cancelUploads(inputs.get(li));
  }
  if (live) paintDraft(li);
}

// The current turn's decision calls (questions and plans) still without a
// result, oldest first: the order the terminal asks them in. A turn or
// thinking after a call means the agent moved on. Another tool call does not:
// the agent makes no new one while a decision waits, so it is a parallel call
// of the same message. Results and harness plumbing don't count either.
function pendingDecisions() {
  const waiting = [];
  if (!view || view.ended || !view.entries) return waiting;
  const list = view.entries;
  for (let i = list.length - 1; i >= 0; i--) {
    const e = list[i];
    if (e.sidechain || e.kind === 'system' || e.kind === 'tool_result') continue;
    if (e.kind !== 'tool_call') break;
    if (isDecisionCard(e) && e.call_id && !questionOutcome(e, list)) waiting.unshift(e);
  }
  return waiting;
}

// The call id of the decision the terminal is showing, or null.
export function currentDecisionId() {
  const waiting = pendingDecisions();
  return waiting.length && !unordered(waiting) ? waiting[0].call_id : null;
}

// Copilot's log does not say which of several open forms the terminal shows,
// and the server refuses them all (src/session_view/screen/copilot_ask.py).
function unordered(waiting) {
  return waiting.length > 1 && waiting[0].name === 'ask_user';
}

// How a waiting call that is not the one on screen reads, or null for a call
// that is not waiting.
function queuedMode(e, waiting) {
  if (!waiting.some(function (w) { return w.call_id === e.call_id; })) return null;
  return unordered(waiting) ? 'unordered' : 'next';
}

// Re-derive every card's mode from what is loaded — after a page load, a
// live tick, a Load older, and a send.
export function syncDecisionCards() {
  disposeQuestionInputs();
  if (!view) return;
  const waiting = pendingDecisions();
  const liveId = currentDecisionId();
  const s = view.session;
  els.transcriptList.querySelectorAll('.tr-ask-item').forEach(function (li) {
    const e = li._trAsk;
    const out = questionOutcome(e, view.entries);
    if (out) {
      if (view.askSent) delete view.askSent[e.call_id];
      paintQuestion(li, out.answers ? 'answered' : 'closed', out);
      return;
    }
    const sent = view.askSent && view.askSent[e.call_id];
    if (sent) {
      paintQuestion(li, 'sent', null, sent === true ? null : sent);
      return;
    }
    const refused = view.askRefused && view.askRefused[e.call_id];
    if (!li._trAnswering || !e.call_id || e.call_id !== liveId || refused) {
      paintQuestion(li, li._trAnswering ? ((!refused && queuedMode(e, waiting)) || 'stale') : 'history', null);
      return;
    }
    paintQuestion(li, detachedSendRefused(s) ? 'console' : 'live', null);
  });
  els.transcriptList.querySelectorAll('.tr-plan-item').forEach(function (li) {
    const e = li._trPlan;
    const out = planOutcome(e, view.entries);
    if (out) paintPlan(li, out.outcome, out);
    else if (li._trAnswering && e.call_id && e.call_id === liveId) {
      paintPlan(li, 'waiting', null, planWhere(s));
    } else paintPlan(li, li._trAnswering ? (queuedMode(e, waiting) || 'stale') : 'history', null);
  });
}

// Send the picks. Re-checks "still the pending question" at the tap — the
// live refresh can trail reality by a tick — then leaves the card locked in
// "sent" until the agent's result lands and closes it.
async function submitAnswer(li, answers) {
  if (!view || li.dataset.mode !== 'live') return;
  // A stopped dictation is still settling into its field: wait for it, as
  // the Board's Send does.
  const set = cardInputs(li);
  if (set.mics.isBusy()) {
    toast('Still transcribing — wait for the transcript, then send', 'error', { icon: 'mic' });
    return;
  }
  if (set.files.some(function (f) { return f.busy(); })) {
    toast('Still uploading — wait for the files, then send', 'error', { icon: 'paperclip' });
    return;
  }
  const target = view;
  const e = li._trAsk;
  if (currentDecisionId() !== e.call_id) {
    toast(ASK_NOT_WAITING, 'error');
    syncDecisionCards();
    return;
  }
  target.askSent = target.askSent || {};
  target.askSent[e.call_id] = true;
  syncDecisionCards();
  try {
    await terminalJsonApi(
      sessionRoute(target.session.session_id, '/answer'),
      { method: 'POST', body: { tool_use_id: e.call_id, answers: answers } }
    );
  } catch (exc) {
    if (exc && exc.status === 502 && /partly sent/.test(exc.message || '')) {
      // Some keys went in: the picker is mid-answer, so the card must not
      // offer a retry that would type over it. It says where to look.
      target.askSent[e.call_id] = exc.message;
      toast(exc.message, 'error');
    } else {
      delete target.askSent[e.call_id];
      if (exc && exc.status === 409) {
        toast(exc.message || ASK_NOT_WAITING, 'error');
        // Behind another question it is still waiting, so the card stays.
        if (!/another question first/.test(exc.message || '')) {
          target.askRefused = target.askRefused || {};
          target.askRefused[e.call_id] = true;
        }
      } else {
        apiFailToast('Answer failed', exc);
      }
    }
    if (view === target) syncDecisionCards();
    return;
  }
  toast('Answer sent', 'good', { icon: 'send-horizontal' });
  if (view !== target) return;
  window.clearTimeout(target.refreshTimer);
  target.refreshTimer = window.setTimeout(function () {
    if (view === target) scheduleLive(0);
  }, SENT_REFRESH_MS);
}

// --- ExitPlanMode card --------------------------------------------
//
// The plan the agent wants approved, through the same escape-first markdown
// renderer as a reply, and how it was answered: approved (and whether it was
// edited first), sent back with the user's feedback, declined, or never
// shown (the agent called the tool outside plan mode). The server reads
// those off the result (src/plan_review.py).
//
// The card itself is read-only. Claude Code can hold the pending call back
// from the transcript until it is answered (measured: 31 s with the picker
// up and the call not on disk), so the transcript cannot say "this plan is
// waiting" reliably, and the picker's first option changes with the
// session's permission mode ("auto-accept edits" vs "switch to BYPASS
// PERMISSIONS"). Answering is the plan panel's (plan-panel.js), which reads the
// terminal's screen instead; a waiting card says where to answer.

export function isPlan(e) {
  return !!e && e.kind === 'tool_call' && e.name === 'ExitPlanMode' && !e.sidechain &&
    typeof e.plan === 'string';
}

// A card of its own beside the turns — never folded into a tool-call run.
export function isDecisionCard(e) {
  return isQuestion(e) || isPlan(e);
}

function planFields(x) {
  return {
    outcome: x.plan_outcome || (x.error === true ? 'declined' : 'answered'),
    feedback: x.plan_feedback || '',
    edited: x.plan_edited === true,
  };
}

// The plan's answer: its paired result, or a standalone one carrying its id
// (the call settled on an earlier tick). null while nothing has come back.
function planOutcome(e, entries) {
  if (e.result != null) return planFields(e);
  const r = (entries || []).find(function (x) {
    return x.kind === 'tool_result' && x.tool_use_id && x.tool_use_id === e.call_id;
  });
  return r ? planFields(r) : null;
}

const PLAN_STATUS = {
  approved: 'Approved',
  sent_back: 'Sent back with feedback',
  declined: 'Not approved',
  not_shown: 'Never shown: the agent was not in plan mode',
  answered: 'Answered',
  stale: 'No longer waiting for an answer',
  next: 'Next: answer the question above first',
  unordered: 'Several decisions are waiting: answer them in the terminal',
  history: 'No answer recorded here',
};

export function renderPlan(e, toolErrors, answering) {
  const li = document.createElement('li');
  li.className = 'tr-plan-item';
  li.dataset.surface = 'chat.plan-card';
  li._trPlan = e;
  li._trAnswering = answering || null;
  if (e.call_id) li.dataset.callId = e.call_id;
  const card = document.createElement('div');
  card.className = 'tr-ask tr-plan';
  tagKey(card, e, 'card');
  const head = document.createElement('div');
  head.className = 'tr-ask-head';
  head.innerHTML = icon('file-text');
  head.appendChild(meta('Plan for approval', e.timestamp));
  card.appendChild(head);
  const body = document.createElement('div');
  body.className = 'tr-md tr-plan-body';
  body.innerHTML = renderMarkdown(e.plan || '');
  linkify(body);
  card.appendChild(body);
  // The route that serves a capped turn's rest cannot serve a plan: a plain note.
  if (e.plan_truncated) card.appendChild(truncControl());
  const feedback = document.createElement('p');
  feedback.className = 'tr-ask-typed tr-plan-feedback';
  feedback.hidden = true;
  card.appendChild(feedback);
  const status = document.createElement('p');
  status.className = 'tr-ask-status';
  status.setAttribute('role', 'status');
  card.appendChild(status);
  const note = toolOutcomeNote(e, toolErrors);
  if (note) {
    const unknown = document.createElement('div');
    unknown.className = 'tr-outcome-unknown';
    unknown.textContent = note;
    card.appendChild(unknown);
  }
  li.appendChild(card);
  // First paint from the entry alone (the Life OS viewer never syncs).
  const out = planOutcome(e, null);
  paintPlan(li, out ? out.outcome : 'history', out);
  return li;
}

// `where` says where to answer a waiting plan.
function paintPlan(li, mode, out, where) {
  li.dataset.mode = mode;
  const card = li.querySelector('.tr-plan');
  // Only a real tool error is a failure: a declined or sent-back plan is
  // the user's answer, even though the harness records it as an error.
  const failed = mode === 'not_shown';
  card.classList.toggle('tr-item-failed', failed);
  let chip = card.querySelector('.tr-ask-head .tr-fail-chip');
  if (failed && !chip) {
    chip = document.createElement('span');
    chip.className = 'tr-fail-chip';
    chip.textContent = 'failed';
    card.querySelector('.tr-ask-head').appendChild(chip);
  } else if (!failed && chip) {
    chip.remove();
  }
  const feedback = card.querySelector('.tr-plan-feedback');
  const said = mode === 'sent_back' && out && out.feedback;
  feedback.hidden = !said;
  feedback.textContent = said ? 'Your feedback: “' + out.feedback + '”' : '';
  let text = PLAN_STATUS[mode] || '';
  if (mode === 'approved' && out && out.edited) text = 'Approved after your edits';
  if (mode === 'waiting') text = 'Waiting for your answer: ' + (where || 'answer it in the terminal');
  card.querySelector('.tr-ask-status').textContent = text;
}

// Where to answer a waiting plan: the console, the plan panel below, or the
// terminal when Chat cannot see its picker.
function planWhere(s) {
  if (s && s.kind === 'remote') return 'answer it in the PC console';
  if (view && view.picker) return 'answer it below';
  return 'Chat can’t see the plan picker on the terminal, so answer it there';
}
