/* The proof judge's verdict on a Done row (src/board/proof_judge.py), under
 * the row's title: what the judge said, then the facts it read (screenshot
 * count and matrix, gate result, diff size).
 *
 * States, from card.verdict.state:
 *   ok          "Judge ok" and the judge's one sentence;
 *   doubt       "Judge: N doubts", each quoted, with Open proof, Looks fine
 *               (records the owner's call) and File a fix (opens the sheet
 *               below, pre-filled; nothing is filed until its File the issue
 *               is tapped, and the server then tells the chief). Either answer
 *               is an outcome for every doubt, so the row leaves the Board;
 *               the server leaves it out of every later poll too;
 *   doubt-unresolved
 *               a doubt the lane could not clear and merged over: "Merged with
 *               N open doubts" in the danger colour, otherwise as doubt;
 *   not_judged  "Not judged" and why. Never shown as a pass.
 * A row with no stored proof has no verdict ("no proof" is proof-chip.js's).
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { el } from '../widgets/dom-utils.js';
import { icon } from '../_vendored/shell/icons/icons.js';
import { plural } from '../shared/format.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { openProof } from './proof-chip.js';

// The fleet's issue-title style: `<Area>: <description>`, at most 72 characters.
const TITLE_MAX = 72;

export function verdictFacts(v) {
  const facts = [];
  if (typeof v.shots === 'number') {
    facts.push(plural(v.shots, 'shot', 'shots') + (v.matrix ? ', ' + v.matrix : ''));
  }
  if (v.gate) facts.push('gate ' + v.gate);
  if (typeof v.additions === 'number' && typeof v.deletions === 'number') {
    facts.push('+' + v.additions + ' −' + v.deletions);
  }
  if (v.merge_record === 'unknown') facts.push('merge record not confirmed');
  return facts.join(' · ');
}

// [glyph, tone, heading] for the verdict's first line.
export function verdictHead(v) {
  const doubts = (v.doubts || []).length;
  if (v.state === 'ok') return ['circle-check', 'success', 'Judge ok'];
  if (v.state === 'doubt') return ['triangle-alert', 'attention', 'Judge: ' + plural(doubts, 'doubt', 'doubts')];
  if (v.state === 'doubt-unresolved') {
    return ['triangle-alert', 'danger', 'Merged with ' + plural(doubts, 'open doubt', 'open doubts')];
  }
  return ['circle-help', 'neutral', 'Not judged'];
}

function quote(text) {
  return el('q', 'board-verdict-quote', text);
}

function verdictButton(label, cls, onClick, opts) {
  const btn = document.createElement('button');
  btn.dataset.track = opts.track;
  if (opts.decision) btn.dataset.rowAction = 'decision';
  btn.type = 'button';
  btn.className = 'board-verdict-btn ' + cls;
  btn.textContent = label;
  btn.addEventListener('click', function () { onClick(btn); });
  return btn;
}

// An answered row leaves at once; the next poll no longer carries it.
function dropRow(block) {
  const row = block.closest('li');
  (row || block).remove();
}

async function looksFine(card, btn, block) {
  btn.disabled = true;
  try {
    await terminalJsonApi(
      '/api/board/proof/' + encodeURIComponent(card.repo) + '/' + encodeURIComponent(card.proof_pr) + '/accept',
      { method: 'POST' },
    );
    dropRow(block);
  } catch (exc) {
    apiFailToast('Could not save "looks fine"', exc);
    btn.disabled = false;
  }
}

export function verdictBlock(card) {
  const v = card.verdict;
  if (!v || card.proof !== 'available') return null;
  const head = verdictHead(v);
  const block = el('div', 'board-verdict');
  block.dataset.state = v.state;
  block.dataset.proofKey = card.repo + '#' + card.number;
  const line = el('div', 'board-verdict-head');
  line.dataset.tone = head[1];
  line.innerHTML = icon(head[0]);
  line.appendChild(el('span', '', head[2]));
  block.appendChild(line);
  const facts = verdictFacts(v);
  if (facts) block.appendChild(el('div', 'board-verdict-facts', facts));
  const doubted = v.state === 'doubt' || v.state === 'doubt-unresolved';
  if (v.state === 'not_judged') {
    block.appendChild(el('p', 'board-verdict-reason', v.reason || 'no reason was recorded'));
  } else if (doubted) {
    (v.doubts || []).forEach(function (d) { block.appendChild(quote(d)); });
  } else if (v.summary) {
    block.appendChild(quote(v.summary));
  }
  if (doubted) {
    const actions = el('div', 'board-verdict-actions');
    actions.append(
      verdictButton('Open proof', 'button-tint',
        function (btn) { openProof(card, btn); }, { track: 'board.verdict-open-proof' }),
      verdictButton('Looks fine', 'button-tint',
        function (btn) { looksFine(card, btn, block); }, { track: 'board.verdict-looks-fine', decision: true }),
      verdictButton('File a fix', 'button-ghost',
        function () { openFixSheet(card, block); }, { track: 'board.verdict-file-fix', decision: true }),
    );
    block.appendChild(actions);
  }
  return block;
}

// A Done row with its verdict, which wraps onto its own line under the title.
export function withVerdict(li, card) {
  const block = verdictBlock(card);
  if (block) {
    li.classList.add('has-verdict');
    li.appendChild(block);
  }
  return li;
}

// `<text>` cut at a word to fit `max` characters, with an ellipsis when cut.
function fitTitle(text, max) {
  if (text.length <= max) return text;
  const cut = text.slice(0, max - 1);
  const space = cut.lastIndexOf(' ');
  return (space > max / 2 ? cut.slice(0, space) : cut).replace(/[\s,.;:]+$/, '') + '…';
}

// The pre-filled issue: a short title in the area of the issue the PR closed,
// the doubts quoted in the body, where the proof is. Edited before filing.
export function fixDraft(card) {
  const v = card.verdict || {};
  const doubts = v.doubts || [];
  const first = doubts[0] || 'the proof judge raised a doubt';
  const area = /^([^:]{1,30}):\s/.exec(card.title || '');
  const title = fitTitle((area ? area[1] : 'Fix') + ': ' + first, TITLE_MAX);
  const body = [
    'The proof judge raised ' + (doubts.length === 1 ? 'a doubt' : doubts.length + ' doubts') +
      ' on the visual proof of PR #' + card.proof_pr + ', which closed #' + card.number + '.',
    '',
    doubts.map(function (d) { return '> ' + d; }).join('\n>\n'),
    '',
    'The proof report is on the Board\'s Done card for #' + card.number +
      '; check it, then fix what it shows.',
  ].join('\n');
  return { title: title, body: body };
}

let fixCard = null;
let fixBlock = null;
let wired = false;

function byId(id) { return document.getElementById(id); }

// The body is as tall as its text, so the sheet is the one thing that scrolls.
// Collapsing it to measure would move the sheet, so its position is put back.
function fitBody() {
  const dialog = byId('proofFixDialog');
  const text = byId('proofFixBody');
  const top = dialog.scrollTop;
  text.style.height = 'auto';
  text.style.height = (text.scrollHeight + text.offsetHeight - text.clientHeight) + 'px';
  dialog.scrollTop = top;
}

async function fileFix(btn) {
  const title = byId('proofFixTitle').value.trim();
  const body = byId('proofFixBody').value.trim();
  if (!title) { toast('Give the issue a title'); return; }
  btn.disabled = true;
  try {
    const res = await jsonApi('/api/board/issues/file', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        repo: fixCard.repo, title: title, body: body,
        proof: { pr: fixCard.proof_pr, issue: fixCard.number },
      }),
    });
    byId('proofFixDialog').close();
    const ref = res.number ? res.repo + '#' + res.number : 'on ' + res.repo;
    if (!res.recorded) {
      toast('Filed ' + ref + ', but the Board could not mark the doubt');
    } else {
      if (fixBlock) dropRow(fixBlock);
      toast(res.chief === 'sent' ? 'Filed ' + ref + ' and sent to the chief'
        : 'Filed ' + ref + '; the chief was not told (' + res.chief + ')');
    }
  } catch (exc) {
    apiFailToast('Could not file the issue', exc);
  } finally {
    btn.disabled = false;
  }
}

function wire() {
  const dialog = byId('proofFixDialog');
  byId('proofFixClose').addEventListener('click', function () { dialog.close(); });
  dialog.addEventListener('click', function (ev) { if (ev.target === dialog) dialog.close(); });
  byId('proofFixFile').addEventListener('click', function () { fileFix(byId('proofFixFile')); });
  byId('proofFixBody').addEventListener('input', fitBody);
  wired = true;
}

export function openFixSheet(card, block) {
  const dialog = byId('proofFixDialog');
  if (!dialog) return;
  if (!wired) wire();
  fixCard = card;
  fixBlock = block || null;
  const draft = fixDraft(card);
  byId('proofFixRepo').textContent = card.repo;
  byId('proofFixTitle').value = draft.title;
  byId('proofFixBody').value = draft.body;
  if (!dialog.open) dialog.showModal();
  fitBody();
}
