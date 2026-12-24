/* The answer sheet's sent answers, one row each, until their work lands.
 *
 * Send stores the sheet's answers with the webapp (POST /api/board/answers),
 * which replies at once and does the slow part after: an owner check's GitHub
 * write, the message to the chief. Each answer is a job with its own state:
 * received, running, done, unconfirmed (sent, nothing confirmed it landed) or
 * failed (with its reason and a Retry). The webapp later turns an unconfirmed
 * message to the chief into done once it finds it in the chief's chat, or
 * marks it `dismissible`, which puts a Dismiss on the row. The Board poll
 * carries every job as `answer_jobs`, read from the webapp's file, so a reload
 * or a second device shows the same rows; this page also keeps the jobs its
 * own requests returned, so a row shows before the next poll.
 *
 * The rows show in the answer sheet and on the Chief's plan card, while a job
 * is unfinished and for DONE_SHOWN_MS after it lands, so a reload or another
 * device finds them on the card with no sheet open.
 */

import { state } from '../state.js';
import { apiFailToast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { el } from '../widgets/dom-utils.js';

// Long enough to see a row tick over on the next poll or two.
export const DONE_SHOWN_MS = 2 * 60 * 1000;

// An answer job's lifecycle, as the webapp's src/board/answer_jobs.py names
// it; the webapp alone moves a job between them.
export const AnswerState = Object.freeze({
  RECEIVED: 'received', RUNNING: 'running', DONE: 'done', UNCONFIRMED: 'unconfirmed', FAILED: 'failed',
});

const STATES = {
  received: { glyph: 'circle-check', text: 'Received' },
  running: { glyph: 'refresh-cw', text: 'Working' },
  done: { glyph: 'circle-check', text: 'Done' },
  unconfirmed: { glyph: 'triangle-alert', text: 'Not confirmed' },
  failed: { glyph: 'octagon-x', text: 'Failed' },
};

// Jobs this page's own requests returned, by key.
const own = {};

// A random key per answer: the webapp runs a key once, so a resubmit or a
// Retry never posts twice.
export function newAnswerKey() {
  return crypto.randomUUID();
}

export function rememberJobs(jobs) {
  (jobs || []).forEach(function (j) { own[j.key] = j; });
}

// A job of this page's own that no poll carries yet, kept this long; after
// that the poll's word is final (the job has left the webapp's file).
const OWN_GRACE_S = 60;

// Every job: the poll's, and this page's where the poll has an older copy or,
// for a just-sent one, none yet. Oldest first.
export function allJobs(polled, nowS) {
  const list = polled || (state.board && state.board.answer_jobs) || [];
  const now = nowS == null ? Date.now() / 1000 : nowS;
  const byKey = {};
  list.forEach(function (j) { byKey[j.key] = j; });
  Object.keys(own).forEach(function (key) {
    const mine = own[key];
    const theirs = byKey[key];
    if (theirs ? (mine.updated_at || 0) > (theirs.updated_at || 0) : now - (mine.created_at || 0) < OWN_GRACE_S) {
      byKey[key] = mine;
    } else if (!theirs) {
      delete own[key];
    }
  });
  return Object.keys(byKey).map(function (k) { return byKey[k]; })
    .sort(function (a, b) { return (a.created_at || 0) - (b.created_at || 0); });
}

// The jobs worth a row now: every unfinished one, a landed one for a while.
export function shownJobs(jobs, nowMs) {
  const now = nowMs == null ? Date.now() : nowMs;
  return jobs.filter(function (j) {
    return j.state !== AnswerState.DONE || now - (j.updated_at || 0) * 1000 < DONE_SHOWN_MS;
  });
}

function ownerRefsIn(jobs, states) {
  return jobs.filter(function (j) {
    return j.kind === 'owner_check' && states.indexOf(j.state) !== -1;
  }).map(function (j) { return j.label; });
}

// Owner-check refs the webapp is still working on.
export function sendingRefs(jobs) {
  return ownerRefsIn(jobs, [AnswerState.RECEIVED, AnswerState.RUNNING]);
}

// Owner-check refs whose answer is with the webapp and not failed: the sheet
// does not ask them again meanwhile. An unconfirmed one may have landed.
export function answeringRefs(jobs) {
  return ownerRefsIn(jobs, [AnswerState.RECEIVED, AnswerState.RUNNING, AnswerState.UNCONFIRMED]);
}

// One row's words: the item (an owner check's ref, or the chief), its state and why.
export function jobText(job) {
  const s = STATES[job.state] || STATES.received;
  const what = job.reason || job.detail || '';
  return { label: job.label === 'chief' ? 'Message to the chief' : job.label, status: s.text, what: what };
}

function rowAction(name, words, job, run, onChanged) {
  const button = el('button', 'button-surface answer-job-action answer-job-' + name.toLowerCase(), name);
  button.type = 'button';
  button.setAttribute('aria-label', name + ' ' + words.label);
  button.addEventListener('click', function () {
    button.disabled = true;
    run(job.key).then(onChanged, onChanged);
  });
  return button;
}

function jobRow(job, onChanged) {
  const s = STATES[job.state] || STATES.received;
  const words = jobText(job);
  const li = el('li', 'answer-job');
  li.dataset.delivery = job.state;
  li.dataset.key = job.key;
  const glyph = el('span', 'answer-job-glyph');
  glyph.setAttribute('aria-hidden', 'true');
  glyph.innerHTML = icon(s.glyph);
  li.appendChild(glyph);
  const body = el('span', 'answer-job-body');
  body.appendChild(el('span', 'answer-job-label', words.label));
  body.appendChild(el('span', 'answer-job-status', words.status + (words.what ? ': ' + words.what : '')));
  li.appendChild(body);
  if (job.state === AnswerState.FAILED) {
    const retry = rowAction('Retry', words, job, retryAnswer, onChanged);
    retry.dataset.track = 'board.answer-retry';
    li.appendChild(retry);
  }
  if (job.state === AnswerState.UNCONFIRMED && job.dismissible) {
    const dismiss = rowAction('Dismiss', words, job, dismissAnswer, onChanged);
    dismiss.dataset.track = 'board.answer-dismiss';
    li.appendChild(dismiss);
  }
  return li;
}

// One row per job; `onChanged` runs after a Retry's or Dismiss's request settles.
export function jobRows(jobs, onChanged) {
  return jobs.map(function (j) { return jobRow(j, onChanged); });
}

// The rows as their own list, for the answer sheet.
export function jobList(jobs, onChanged) {
  const ul = el('ul', 'answer-jobs');
  ul.setAttribute('aria-label', 'Sent answers');
  ul.setAttribute('aria-live', 'polite');
  jobRows(jobs, onChanged).forEach(function (li) { ul.appendChild(li); });
  return ul;
}

async function retryAnswer(key) {
  try {
    const res = await terminalJsonApi('/api/board/answers/' + encodeURIComponent(key) + '/retry', { method: 'POST' });
    if (res && res.job) rememberJobs([res.job]);
  } catch (exc) {
    apiFailToast('Retry not sent', exc);
  }
}

// The row leaves at once, without waiting for the next poll.
async function dismissAnswer(key) {
  try {
    await terminalJsonApi('/api/board/answers/' + encodeURIComponent(key) + '/dismiss', { method: 'POST' });
    delete own[key];
    if (state.board && state.board.answer_jobs) {
      state.board.answer_jobs = state.board.answer_jobs.filter(function (j) { return j.key !== key; });
    }
  } catch (exc) {
    apiFailToast('Not dismissed', exc);
  }
}
