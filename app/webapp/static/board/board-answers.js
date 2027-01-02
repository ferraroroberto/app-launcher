/* The chief's answer sheet.
 *
 * The Chief's-plan card (board.js) lists what waits on Roberto. This
 * module is the one-shot way to answer all of it: a sheet in the style of the
 * transcript's AskUserQuestion card (the same `.tr-ask-*` rows) with
 * one block per waiting item, in file order: the repo and ref, the question,
 * the detail, the options (single- or multi-select, the recommended one
 * labelled "(Recommended)" and already picked), an Other field on every item (text, mic and
 * paperclip), and an "Anything else"
 * box under them all. The chief's recommendation shows as its own
 * quiet line only when it marks no option — the label already says it.
 * One toggle above the questions clears every pick, or picks all the
 * recommended ones again.
 * Anything else is the shared composer (composer.js, as a field): dictation
 * and image paste as in Chat, an attachment stored on the chief's session
 * and appended as its path, exactly as a Chat send carries it. Send composes
 * one plain-text message and sends it through the path the chat bar already
 * uses (board-dispatch.js::sendToChief), so the sheet adds no second way into
 * the chief's PTY.
 *
 * The app never writes the plan file: the chief removes the items it has
 * taken, and a block's Remove question asks fleet-config's writer to drop a
 * moot one with no message (question-dismiss.js). Until the chief removes them,
 * the items sent are marked "answered, waiting for the chief" on every device:
 * the webapp records them as it receives the message, the plan the Board polls
 * carries them back as `answered`, and a second answer to one comes back in
 * `already`, not sent. This page also remembers what it
 * sent, in memory, so its own marks show at once. The card's "Answer N
 * questions" and the sheet skip answered items.
 *
 * The sheet is built when it opens and never by the 5 s poll, so a poll
 * can't wipe an answer being typed; the poll only re-gates Send
 * (syncChiefAnswers) on whether the chief is running.
 *
 * Every item, in both sheets, also takes files (answer-files.js): a paperclip
 * and image paste beside its text, stored on the chief's session as Chat stores
 * them. A chief answer carries each path under its line; an owner-check answer
 * posts to GitHub only how many files it has, and the chief gets the paths in
 * the one message below.
 *
 * Owner checks (owner-checks.js) have their own sheet, the same dialog in
 * `owner` mode, its items drawn from the same option and Other parts as a chief
 * question (answer-item.js) and Anything else under them: the chief's
 * questions unblock work in flight, an owner check waits on the owner's own
 * schedule, so neither sheet lists the other's items. Validated, Done and
 * Pending need no chief; a Problem, a Pause or a Close does, since the chief
 * acts on it.
 *
 * Send stores everything with the webapp in one request (POST
 * /api/board/answers) and the sheet takes the next answer at once: the webapp
 * applies each owner-check answer on its own (GitHub, or the launcher's own
 * mark), then tells the chief what landed in one message. Each answer is a
 * row at the top of the sheet (answer-jobs.js) that ticks as it lands, or
 * turns red with its reason and a Retry. With nothing left to ask, the same
 * button reads Close.
 */

import { els, state } from '../state.js';
import { apiFailToast, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { el } from '../widgets/dom-utils.js';
import { recheckDictation } from '../shared/voice-gate.js';
import { growTextarea, mountComposer } from '../composer/composer.js';
import { uploadSessionFile } from '../terminal/terminal-compose.js';
import { linkify } from '../chat/transcript-text.js';
import { chiefSessionId, sendToChief } from './board-dispatch.js';
import { markLooked } from './journal-look.js';
import { markDigestRead } from './morning-digest.js';
import { dictationMics, optionList, otherRow, paintOptions } from './answer-item.js';
import {
  attachedLines, disposeAnswerFiles, emptyFiles, filesUploading, mountAnswerFiles, syncAnswerFiles,
} from './answer-files.js';
import { renderBoard } from './board.js';
import { itemKey, markSent } from './chief-keys.js';
import {
  emptyOwnerDraft, groupLabel, ownerAnswerOf, ownerMessageLine, ownerNeedsChief, ownerSheetBlock,
  ownerSheetKey, shownOwnerItems,
} from './owner/owner-checks.js';
import { allJobs, answeringRefs, jobList, newAnswerKey, rememberJobs, shownJobs } from './answer-jobs.js';
import { canRemove, removeQuestion } from './questions/question-dismiss.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { safeUrl } from '../_vendored/data/safe-link/safe-link.js';

const PICKS_LABEL = { clear: 'Clear all', recommend: 'Pick all recommended' };
// Question and answer are joined by an arrow in the message the chief
// parses. It is message text, never a rendered glyph, so it is spelled as an
// escape (the no-glyph guard reads raw source).
const ANSWER_SEP = ' \u2192 ';

// The open sheet: its mode ('chief' | 'owner'), the plan it was built from,
// one draft per item ({ picks: [option index], other: '' }), and Anything
// else's text while the sheet is closed (the composer drops its own on close).
// The chief drafts stay in the sheet across an owner-mode open, so switching
// between the two sheets never loses what was typed.
let sheet = null;
// Anything else: the shared composer, mounted once.
let also = null;
// One dictation per Other field in the open sheet, disposed when the
// sheet closes or is rebuilt so no mic outlives the fields it types into.
const otherMics = dictationMics();
// Whether the chief is running, as the Board last read it.
let chiefRun = '';
let sending = false;
// Owner-check drafts by ref, kept across opens until their answer lands.
const ownerDrafts = {};

// A fresh draft starts on the chief's recommendation: the recommended option
// is already picked (every recommended one on a multi-select), so a sheet the
// owner agrees with is one tap on Send. A pick is still a tap to change.
function emptyChiefDraft(item) {
  return { picks: recommendedPicks(item), other: '', files: emptyFiles() };
}

function recommendedPicks(item) {
  const picks = [];
  ((item && item.options) || []).forEach(function (opt, i) {
    if (opt.recommended && (item.multi || !picks.length)) picks.push(i);
  });
  return picks;
}

function ownerDraft(item) {
  if (!ownerDrafts[item.ref]) ownerDrafts[item.ref] = emptyOwnerDraft();
  return ownerDrafts[item.ref];
}

// ---------------------------------------------------------- all picks

// What picking all gives one question: the recommendation, except on a
// single-select with typed text, where the typed words are the answer.
function restoredPicks(item, draft) {
  return !item.multi && draft.other.trim() ? [] : recommendedPicks(item);
}

// The toggle offers the action that applies now: clear while any shown
// question has a pick, otherwise pick the recommended ones.
export function picksAction(drafts, shown) {
  return shown.some(function (i) { return drafts[i].picks.length > 0; }) ? 'clear' : 'recommend';
}

// Every shown question at once. Only picks change: typed text and files stay,
// and a question the repo filter hid keeps its draft.
export function togglePicks(items, drafts, shown) {
  const clear = picksAction(drafts, shown) === 'clear';
  shown.forEach(function (i) {
    drafts[i].picks = clear ? [] : restoredPicks(items[i], drafts[i]);
  });
}

function syncPicksToggle() {
  const button = els.chiefAnswersPicks;
  const action = picksAction(sheet.drafts, sheet.shown);
  button.textContent = PICKS_LABEL[action];
  // Nothing to pick when typed text answers every recommended question.
  button.disabled = action === 'recommend' && !sheet.shown.some(function (i) {
    return restoredPicks(sheet.items[i], sheet.drafts[i]).length > 0;
  });
}

function paintPicks(block, draft) {
  paintOptions(block, function (i) { return draft.picks.indexOf(i) !== -1; });
}

function onPicksToggle() {
  togglePicks(sheet.items, sheet.drafts, sheet.shown);
  // The list holds the shown questions' blocks first, in `shown` order.
  sheet.shown.forEach(function (i, n) { paintPicks(els.chiefAnswersList.children[n], sheet.drafts[i]); });
  syncDone();
}

// ------------------------------------------------------------ compose

function oneLine(text) {
  return String(text || '').split(/\s+/).filter(Boolean).join(' ');
}

function answerText(item, draft) {
  const picked = (item.options || [])
    .filter(function (_opt, i) { return draft.picks.indexOf(i) !== -1; })
    .map(function (opt) { return opt.label + (opt.recommended ? ' (recommended)' : ''); });
  const parts = [];
  if (picked.length) parts.push(picked.join(', '));
  const other = oneLine(draft.other);
  if (other) parts.push('Other: ' + other);
  return parts.join('; ');
}

// The one message Send sends. One line per answered item, numbered by its
// position in the plan, tagged with its ref (or repo) and — when the chief
// gave it one — its id, so the chief can find the item to remove:
//   Answers from the Board (2 of 3):
//   1. [fleet-config#<n>] Approve the four plans? → Yes, all four (recommended) {id: q-plans}
//      Attached: <path>   (one per file, under its item's line)
//   2. [skill-repo#<n>] Blank the old passwords? → Other: only the transcripts
//   Skipped: 3
//   Also: <anything-else text>
// Anything else goes as typed (trimmed), not folded to one line: an attached
// file is its own paragraph, as a Chat send carries it. `shown` lists the
// plan positions the sheet offered (a Board repo filter narrows it);
// an item the filter hid was never asked, so it is neither answered nor
// "Skipped", and the count is out of what was shown.
export function composeAnswers(items, drafts, extra, shown, ownerLines, ownerGroup) {
  const lines = [];
  const skipped = [];
  let answered = 0;
  const indices = shown || allIndices(items);
  const owner = ownerLines || [];
  indices.forEach(function (i) {
    const item = items[i];
    const answer = answerText(item, drafts[i]);
    const files = drafts[i].files || [];
    if (!answer && !files.length) {
      skipped.push(i + 1);
      return;
    }
    answered++;
    const tag = item.ref || item.repo;
    lines.push((i + 1) + '. ' + (tag ? '[' + tag + '] ' : '')
      + oneLine(item.question || item.text) + ANSWER_SEP + (answer || '(files only)')
      + (item.id ? ' {id: ' + item.id + '}' : ''));
    attachedLines(files).forEach(function (line) { lines.push(line); });
  });
  const out = indices.length || !owner.length
    ? ['Answers from the Board (' + answered + ' of ' + indices.length + '):'].concat(lines)
    : [];
  if (skipped.length) out.push('Skipped: ' + skipped.join(', '));
  if (owner.length) out.push(ownerHeading(ownerGroup));
  owner.forEach(function (line) { out.push(line); });
  const also = String(extra || '').trim();
  if (also) out.push('Also: ' + also);
  return out.join('\n');
}

// The line the chief reads owner-check answers under; the group they came
// from after the colon, so the heading itself stays the one the chief reads.
function ownerHeading(group) {
  return 'Owner checks answered on the Board:' + (group ? ' ' + group : '');
}

// Anything else, in either sheet: the owner's word to the chief beyond the items.
function alsoText() {
  return also && sheet ? also.textarea.value : '';
}

function allIndices(items) {
  return items.map(function (_item, i) { return i; });
}

// Files alone answer a chief question: they are what the owner has to say.
function hasAnswer(item, draft) {
  return !!answerText(item, draft) || draft.files.length > 0;
}

function answeredCount() {
  return sheet.shown.filter(function (i) { return hasAnswer(sheet.items[i], sheet.drafts[i]); }).length;
}

// An owner answer with the files that ride to the chief. Files with no answer
// are not here at all: they stay in their draft.
function ownerAnswers() {
  return sheet.owner
    .map(function (item) {
      const draft = ownerDraft(item);
      const ans = ownerAnswerOf(item, draft);
      return { item: item, ans: ans, files: ans ? draft.files.slice() : [] };
    })
    .filter(function (x) { return !!x.ans; });
}

// Files stored in the open sheet, both modes.
function sheetFileCount() {
  if (!sheet) return 0;
  return sheet.shown.reduce(function (n, i) { return n + sheet.drafts[i].files.length; }, 0)
    + sheet.owner.reduce(function (n, item) { return n + ownerDraft(item).files.length; }, 0);
}

// One item's files control: the paperclip, its progress and chips. The chief
// session takes the upload, so with none running it waits, with a note.
function itemFiles(draft, label) {
  return mountAnswerFiles({
    template: els.boardAnswerAttachTemplate,
    draft: draft,
    label: label,
    chiefOn: function () { return !!chiefSessionId(); },
    upload: uploadToChief,
    sheetUsed: sheetFileCount,
    onChange: syncDone,
  });
}

// --------------------------------------------------------------- render

function renderItem(item, index) {
  const draft = sheet.drafts[index];
  const block = el('section', 'tr-ask chief-answer');
  block.dataset.key = itemKey(item, index);

  block.appendChild(answerHead(item, index));

  const question = item.question || item.text;
  block.appendChild(linked(el('p', 'tr-ask-question', question)));
  if (item.detail) block.appendChild(linked(el('p', 'tr-ask-hint chief-answer-detail', item.detail)));
  const options = item.options || [];
  // A recommended option says so in its own label; only a recommendation
  // that marks none needs a line of its own — quiet text, not a card.
  if (item.recommendation && !options.some(function (o) { return o.recommended; })) {
    block.appendChild(el('p', 'tr-ask-hint chief-answer-rec', 'Recommended: ' + item.recommendation));
  }

  const paint = function () { paintPicks(block, draft); };
  // Other, on every item; an item with no options is answered here alone. The
  // field's text, typed or dictated, is the draft (the dictation is the one
  // Anything else and the chat bar use, its transcript landing in the field for
  // review before Send).
  const other = otherRow({
    value: draft.other,
    placeholder: options.length ? 'Other' : 'Your answer',
    ariaLabel: (options.length ? 'Other answer to: ' : 'Answer to: ') + (question || 'the question'),
    files: itemFiles(draft, 'question ' + (index + 1)),
    mic: otherMics.mic,
    trailing: canRemove(item) ? removeButton(item, index) : null,
    onInput: function (field) {
      draft.other = field.value;
      // Single-select: typing is the answer, so it drops a pick.
      if (!item.multi && field.value.trim() && draft.picks.length) {
        draft.picks = [];
        paint();
      }
      syncDone();
    },
  });

  if (options.length) {
    if (item.multi) block.appendChild(el('p', 'tr-ask-hint', 'Pick any number'));
    block.appendChild(optionList({
      groupLabel: question || 'Options',
      options: options.map(function (opt) {
        return { label: opt.label + (opt.recommended ? ' (Recommended)' : ''), description: opt.description,
          recommended: opt.recommended };
      }),
      track: 'board.answer-option',
      onPick: function (oi) {
        const at = draft.picks.indexOf(oi);
        if (item.multi) {
          if (at === -1) draft.picks.push(oi); else draft.picks.splice(at, 1);
        } else {
          // Single-select: a tap picks this one (or clears it), and replaces
          // anything typed into Other, as the transcript card does.
          draft.picks = at === -1 ? [oi] : [];
          if (draft.picks.length) {
            draft.other = '';
            other.input.value = '';
          }
        }
        paint();
        syncDone();
      },
    }));
  }

  block.appendChild(other.row);
  block.appendChild(other.count);
  block.appendChild(other.files.extra);
  paint();
  return block;
}

// Remove question: drops a moot question from the chief's plan with no
// message to the chief (question-dismiss.js). Its block leaves the sheet at
// once; an Undo, or a removal the webapp refused, brings it back where it was,
// its draft intact. A trash icon at the right end of the Other row, like the
// mic and the paperclip; a first tap only arms it (it turns danger and says
// Confirm delete), a second tap within ARM_MS removes, and a timeout, a tap
// anywhere else or a re-render of the sheet disarms it.
const ARM_MS = 4000;

function removeButton(item, index) {
  const btn = document.createElement('button');
  btn.dataset.track = 'board.answer-remove';
  btn.type = 'button';
  btn.className = 'icon-button danger tr-ask-remove chief-answer-remove';
  btn.title = 'Remove question';
  btn.setAttribute('aria-label', 'Remove question');
  btn.innerHTML = icon('trash-2');
  // Its own line under the row (joined to it on the first arm), so it never
  // covers the option above.
  const tip = el('span', 'tr-ask-remove-tip', 'Confirm delete');
  tip.hidden = true;
  tip.setAttribute('aria-hidden', 'true');

  let timer = null;
  const away = function (e) { if (!btn.contains(e.target)) disarm(); };
  function disarm() {
    clearTimeout(timer);
    timer = null;
    document.removeEventListener('pointerdown', away, true);
    btn.classList.remove('is-armed');
    btn.title = 'Remove question';
    btn.setAttribute('aria-label', 'Remove question');
    tip.hidden = true;
  }
  function arm() {
    btn.classList.add('is-armed');
    btn.title = 'Confirm delete';
    btn.setAttribute('aria-label', 'Confirm delete');
    if (!tip.parentNode && btn.parentNode) btn.parentNode.appendChild(tip);
    tip.hidden = false;
    timer = setTimeout(disarm, ARM_MS);
    document.addEventListener('pointerdown', away, true);
  }

  btn.addEventListener('click', function () {
    if (!btn.classList.contains('is-armed')) { arm(); return; }
    disarm();
    const before = sheet.shown.slice();
    const version = sheet.version;
    removeQuestion(sheet.plan, item, {
      host: els.chiefAnswersToast,
      onRestore: function () {
        if (!sheet || sheet.mode !== 'chief' || sheet.version !== version || !els.chiefAnswersDialog.open) return;
        const back = before.filter(function (i) { return i === index || sheet.shown.indexOf(i) !== -1; });
        openSheet('chief', sheet.plan, chiefRun, back, sheet.owner, itemKey(item, index));
      },
    });
    openSheet('chief', sheet.plan, chiefRun, sheet.shown.filter(function (i) { return i !== index; }), sheet.owner, null);
  });
  return btn;
}

// A line of the chief's own words, its bare http(s) URLs made tappable: the
// owner answers from the phone, where a plain-text URL can only be copied.
function linked(node) {
  linkify(node);
  return node;
}

// An item's head: its number, then its repo and its ref (a link when it has one).
function answerHead(item, index) {
  const head = el('div', 'tr-ask-head chief-answer-head');
  head.appendChild(el('span', 'chief-answer-num', String(index + 1)));
  if (item.repo) head.appendChild(el('span', 'tr-ask-header chief-answer-repo', item.repo));
  if (item.ref) {
    if (item.ref_url) {
      const a = el('a', 'chief-answer-ref', item.ref);
      a.href = safeUrl(item.ref_url);
      a.target = '_blank';
      a.rel = 'noopener';
      head.appendChild(a);
    } else {
      head.appendChild(el('span', 'chief-answer-ref', item.ref));
    }
  }
  return head;
}

// Nothing left to ask: every answer is with the webapp, which tracks it with
// the sheet open or shut, so the one thing left to do here is close.
function nothingLeft() {
  return !sheet.shown.length && !sheet.owner.length;
}

// The main button reads Close once nothing is left to ask. Before that it is
// Send, live with something to say and, when any of it is for the chief
// (its questions, Anything else, a Problem), the chief running; the note
// says why when it isn't, never a silent grey button.
function syncDone() {
  const done = els.chiefAnswersDone;
  const note = els.chiefAnswersNote;
  if (!done || !sheet) return;
  // Every pick and keystroke lands here, so the toggle's label follows too.
  syncPicksToggle();
  const owner = ownerAnswers();
  const forChief = answeredCount() > 0 || !!alsoText().trim()
    || owner.some(function (x) { return ownerNeedsChief(x.ans, x.files); });
  const finished = nothingLeft();
  let why = '';
  if (!finished && !forChief && !owner.length) {
    why = sheet.mode === 'owner'
      ? 'Pick an answer or type one in Other first.'
      : 'Pick or type an answer first. Unanswered questions are sent as skipped.';
  } else if (forChief && chiefRun !== 'running') {
    why = chiefRun === 'unknown' ? 'Chief status unknown — session-host unreachable.' : 'Chief not running.';
  }
  done.textContent = finished ? 'Close' : 'Send';
  done.disabled = !finished && (sending || !!why);
  note.textContent = finished ? 'All sent. Each answer above ticks when it lands.' : why;
  note.hidden = !note.textContent;
}

// ---------------------------------------------------------------- public

// The Board's poll reports whether the chief runs ('running' | 'stopped' |
// 'unknown'); an open sheet re-gates Send on it.
export function syncChiefAnswers(run) {
  chiefRun = run || '';
  syncAnswerFiles();
  syncDone();
  paintSheetJobs();
}

// The sent answers' rows at the top of an open sheet, from the poll and this
// page's own requests.
function paintSheetJobs() {
  const host = els.chiefAnswersJobs;
  if (!host || !sheet) return;
  const jobs = shownJobs(allJobs());
  const sig = JSON.stringify(jobs);
  if (host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.hidden = !jobs.length;
  host.replaceChildren(jobList(jobs, function () {
    paintSheetJobs();
    renderBoard();
  }));
}

// The chief sheet. `shown` is the plan positions to ask: the Board's repo
// filter minus what is already answered; omitted, every item. Drafts stay
// indexed by plan position, so narrowing or widening it between opens keeps
// whatever was typed. `startAt`, a plan position among them, opens the sheet
// scrolled to that question: a tap on its Board row.
export function openChiefAnswers(plan, run, shown, startAt) {
  const ok = !!plan && plan.state === 'ok';
  const items = ok ? plan.waiting_on_roberto || [] : [];
  const indices = ok ? shown || allIndices(items) : [];
  if (!indices.length) return;
  openSheet('chief', plan, run, indices, [], startAt == null ? null : itemKey(items[startAt], startAt));
}

// The owner sheet: one group's owner checks the Board shows (`kind`, Before
// start or Validate; omitted, both), scrolled to `startRef` (the tapped item).
// It needs no plan; one that is there only keeps the chief sheet's drafts
// through the open.
export function openOwnerAnswers(plan, run, startRef, kind) {
  const owner = unansweredOwnerItems(kind);
  if (!owner.length) return;
  openSheet('owner', plan, run, [], owner, startRef ? ownerSheetKey({ ref: startRef }) : null, kind || null);
}

// The group's owner checks, less those whose answer is with the webapp now.
function unansweredOwnerItems(kind) {
  const answering = answeringRefs(allJobs());
  return shownOwnerItems(state.board, kind).filter(function (it) { return answering.indexOf(it.ref) === -1; });
}

function openSheet(mode, plan, run, indices, owner, startKey, ownerKind) {
  const dialog = els.chiefAnswersDialog;
  if (!dialog) return;
  const ok = !!plan && plan.state === 'ok';
  const items = ok ? plan.waiting_on_roberto || [] : [];
  const version = ok ? plan.updated_at || '' : null;
  // Reopening the same version of the plan keeps what was typed.
  const same = sheet && sheet.version === version
    && sheet.items.length === items.length
    && sheet.items.every(function (it, i) { return itemKey(it, i) === itemKey(items[i], i); });
  sheet = {
    mode: mode,
    plan: ok ? plan : null,
    version: version,
    items: items,
    owner: owner,
    ownerKind: ownerKind || null,
    shown: indices,
    drafts: same ? sheet.drafts : items.map(emptyChiefDraft),
    also: same ? sheet.also : '',
  };
  const chief = mode === 'chief';
  also.textarea.value = sheet.also;
  growTextarea(also.textarea);
  also.setAvailability({ ocr: !!(state.status && state.status.screenshot_ocr) });
  also.syncMic();
  recheckDictation();
  otherMics.dispose();
  disposeAnswerFiles();
  const blocks = indices.map(function (i) { return renderItem(items[i], i); });
  owner.forEach(function (item) {
    const draft = ownerDraft(item);
    blocks.push(ownerSheetBlock(item, draft, syncDone, otherMics.mic,
      itemFiles(draft, item.ref)));
  });
  els.chiefAnswersList.replaceChildren.apply(els.chiefAnswersList, blocks);
  // With everything sent there is nothing for Anything else to ride with.
  els.chiefAnswersAlso.closest('.chief-answers-also').hidden = !blocks.length;
  // Pre-picked answers are a send, not a suggestion: say so when a shown
  // question has a recommendation, and offer to drop or restore them all.
  const recommends = chief && indices.some(function (i) {
    return recommendedPicks(items[i]).length > 0;
  });
  els.chiefAnswersDefaults.hidden = !recommends;
  els.chiefAnswersPicks.hidden = !recommends;
  els.chiefAnswersTitleText.textContent = chief ? 'Answer the chief'
    : 'Owner checks' + (ownerKind ? ': ' + groupLabel(ownerKind) : '');
  syncChiefAnswers(run);
  if (!dialog.open) dialog.showModal();
  const start = startKey == null ? null
    : els.chiefAnswersList.querySelector('[data-key="' + CSS.escape(startKey) + '"]');
  // The dialog is the scroller, scrolled by hand two frames on: in WebKit
  // the modal's autofocused title scrolls itself into view on the
  // first frame after showModal(), undoing an earlier scroll, and it ignores
  // scrollIntoView() inside the modal altogether.
  if (start) {
    requestAnimationFrame(function () { requestAnimationFrame(function () {
      dialog.scrollTop += start.getBoundingClientRect().top - dialog.getBoundingClientRect().top;
    }); });
  }
}

// The request Send makes: each owner-check answer with its own key, and the
// message to the chief, which the webapp completes with the owner checks that
// landed. `tell` is false when nothing in it is for the chief.
function answersBody(owner, keys, tell) {
  const ownerBody = owner.map(function (x) { return Object.assign({ key: x.key }, x.ans); });
  if (!tell) return { owner: ownerBody, chief: null };
  const lines = owner.map(function (x) {
    return { key: x.key, line: ownerMessageLine(x.item, x.ans, x.files) };
  }).filter(function (x) { return !!x.line; });
  const plan = sheet.plan;
  return {
    owner: ownerBody,
    chief: {
      key: newAnswerKey(),
      head: sheet.shown.length ? composeAnswers(sheet.items, sheet.drafts, '', sheet.shown, [], '') : '',
      owner_heading: ownerHeading(sheet.ownerKind ? groupLabel(sheet.ownerKind) : ''),
      owner_lines: lines,
      also: alsoText(),
      plan_updated_at: plan ? plan.updated_at || '' : '',
      answered_ids: keys,
    },
  };
}

// Owner-check answers per request: under the route's cap of 30, so a long
// group goes in several requests, the chief message with the last one.
export const ANSWERS_PER_REQUEST = 20;

// POST `body` in requests of ANSWERS_PER_REQUEST, one after another, stopping
// at the first that fails. Resolves to `{keys, chief, failed}`: the keys the
// webapp stored, whether the chief message was among them, and the error that
// stopped the rest (null when all went).
async function storeAnswers(body) {
  const stored = { keys: [], chief: false, failed: null, already: [] };
  for (let at = 0; at === 0 || at < body.owner.length; at += ANSWERS_PER_REQUEST) {
    const last = at + ANSWERS_PER_REQUEST >= body.owner.length;
    const part = { owner: body.owner.slice(at, at + ANSWERS_PER_REQUEST), chief: last ? body.chief : null };
    try {
      const res = await terminalJsonApi('/api/board/answers', { method: 'POST', body: part });
      const jobs = (res && res.jobs) || [];
      rememberJobs(jobs);
      stored.already = stored.already.concat((res && res.already) || []);
      jobs.forEach(function (j) { stored.keys.push(j.key); });
      stored.chief = stored.chief || (!!part.chief && stored.keys.indexOf(part.chief.key) !== -1);
    } catch (exc) {
      stored.failed = exc;
      if (!stored.keys.length) apiFailToast('Answers not sent', exc);
      break;
    }
  }
  return stored;
}

// What the webapp did not send again, each with the answer it already holds.
function refusedText(already) {
  return already.map(function (a) {
    if (a.reason !== 'answered') return 'Not sent: a question is no longer waiting.';
    // The record holds the message line: its number and id are the chief's, not the reader's.
    const line = String(a.answer || '').replace(/^\d+\. /, '').replace(/ \{id: [^}]*\}$/, '');
    return 'Already answered, not sent again' + (line ? ': ' + line : '.');
  }).join('\n');
}

async function submitAnswers() {
  if (!sheet || sending) return;
  // A stopped dictation is still settling into the box: wait for it,
  // as the composer's own Send does.
  if (also.isBusy() || otherMics.isBusy()) {
    toast('Still transcribing — wait for the transcript, then tap Send', 'error', { icon: 'mic' });
    return;
  }
  if (filesUploading() || also.isUploading()) {
    toast('Still uploading — wait for the files, then tap Send', 'error', { icon: 'paperclip' });
    return;
  }
  const plan = sheet.plan;
  const owner = ownerAnswers().map(function (x) { return Object.assign({ key: newAnswerKey() }, x); });
  const keys = sheet.shown
    .filter(function (i) { return hasAnswer(sheet.items[i], sheet.drafts[i]); })
    .map(function (i) { return itemKey(sheet.items[i], i); });
  const forChief = keys.length > 0 || !!alsoText().trim()
    || owner.some(function (x) { return !!ownerMessageLine(x.item, x.ans, x.files); });
  // With no chief running only Validated / Done / Later get this far
  // (syncDone): GitHub holds them, and the chief reads them there.
  const tell = forChief && chiefRun === 'running';
  // Locked only while the answers are stored: the webapp replies before any slow work.
  sending = true;
  syncDone();
  const stored = await storeAnswers(answersBody(owner, keys, tell));
  sending = false;
  owner.forEach(function (x) { if (stored.keys.indexOf(x.key) !== -1) delete ownerDrafts[x.item.ref]; });
  // Questions another send already holds, or that no longer wait: not sent again.
  const refused = stored.already.map(function (a) { return a.key; });
  if (!stored.keys.length && !refused.length) {
    // Nothing was stored: the sheet keeps every answer, to send again.
    syncDone();
    return;
  }
  const told = tell && stored.chief;
  const done = (told ? keys : []).concat(refused);
  if (done.length) {
    if (plan) markSent(plan, done);
    // Sent: the drafts it carried are done with, so the next open starts
    // clean. One typed for an item the filter hid was not sent, and stays.
    // The close handler saves the box into `sheet.also`, so empty the box.
    sheet.shown.forEach(function (i) {
      if (told || refused.indexOf(itemKey(sheet.items[i], i)) !== -1) {
        sheet.drafts[i] = emptyChiefDraft(sheet.items[i]);
      }
    });
    if (told) {
      also.textarea.value = '';
      sheet.also = '';
    }
  }
  // Submitting answers is a look at the Board, with the chief running or not.
  markLooked();
  markDigestRead();
  renderBoard();
  if (stored.failed) {
    apiFailToast('Some answers not sent: they stay in the sheet to send again', stored.failed);
  } else if (refused.length) {
    // The sheet's own toast: the page's sits under the open dialog.
    toast(refusedText(stored.already), 'error',
      { icon: 'triangle-alert', host: els.chiefAnswersToast, ms: 9000 });
  } else {
    toast('Received: each answer ticks when it lands', 'good', { icon: 'circle-check' });
  }
  // The sheet stays open on its rows, asking only what is still unanswered.
  const left = sheet.shown.filter(function (i) { return done.indexOf(itemKey(sheet.items[i], i)) === -1; });
  const ownerLeft = sheet.mode === 'owner' ? unansweredOwnerItems(sheet.ownerKind) : [];
  openSheet(sheet.mode, plan, chiefRun, left, ownerLeft, null, sheet.ownerKind);
}

// An attachment is stored on the running chief's session, as Chat stores one
// on its session's; with no chief there is nowhere to put it.
export function uploadToChief(file, signal, kind) {
  const sid = chiefSessionId();
  if (!sid) return Promise.reject(new Error('the chief is not running'));
  return uploadSessionFile(sid, file, signal, kind);
}

function onMainButton() {
  if (sheet && nothingLeft()) els.chiefAnswersDialog.close();
  else submitAnswers();
}

export function wireChiefAnswers() {
  if (!els.chiefAnswersDialog) return;
  also = mountComposer(els.chiefAnswersAlso, {
    placeholder: 'Anything else for the chief',
    field: true,
    upload: uploadToChief,
    onChange: syncDone,
  });
  also.setPlaceholder('Anything else for the chief');
  els.chiefAnswersClose.addEventListener('click', function () {
    els.chiefAnswersDialog.close();
  });
  // However it closes (either Close, Esc): keep the text for a reopen of
  // the same plan, then reset the composer so a recording or a staged
  // screenshot never outlives the sheet.
  els.chiefAnswersDialog.addEventListener('close', function () {
    if (sheet) sheet.also = alsoText();
    also.reset();
    otherMics.dispose();
    disposeAnswerFiles();
  });
  els.chiefAnswersPicks.addEventListener('click', onPicksToggle);
  els.chiefAnswersDone.addEventListener('click', onMainButton);
}
