/* The proof judge's verdict on a Done row (src/board/proof_judge.py), under
 * the row's title: what the judge said, then the facts it read (screenshot
 * count and matrix, gate result, diff size).
 *
 * States, from card.verdict.state:
 *   ok          "Judge ok" and the judge's one sentence;
 *   doubt       "Judge: N doubts", each quoted, with Open proof, Looks fine
 *               (records the owner's call; the row stops asking) and File a fix
 *               (opens the sheet below, pre-filled; nothing is filed until
 *               its File the issue is tapped);
 *   not_judged  "Not judged" and why. Never shown as a pass.
 * A row with no stored proof has no verdict ("no proof" is proof-chip.js's).
 */

import { apiFailToast, jsonApi, toast } from '../api.js';
import { el } from '../dom-utils.js';
import { icon } from '../_vendored/icons/icons.js';
import { plural } from '../shared/format.js';
import { terminalJsonApi } from '../webauthn.js';
import { openProof } from './proof-chip.js';

const TITLE_MAX = 256;

export function verdictFacts(v) {
  const facts = [];
  if (typeof v.shots === 'number') {
    facts.push(plural(v.shots, 'shot', 'shots') + (v.matrix ? ', ' + v.matrix : ''));
  }
  if (v.gate) facts.push('gate ' + v.gate);
  if (typeof v.additions === 'number' && typeof v.deletions === 'number') {
    facts.push('+' + v.additions + ' −' + v.deletions);
  }
  return facts.join(' · ');
}

// [glyph, tone, heading] for the verdict's first line.
export function verdictHead(v) {
  const doubts = (v.doubts || []).length;
  if (v.state === 'ok') return ['circle-check', 'success', 'Judge ok'];
  if (v.state === 'doubt' && v.accepted_at) {
    return ['circle-check', 'neutral', 'Looks fine, your call (' + plural(doubts, 'doubt', 'doubts') + ' set aside)'];
  }
  if (v.state === 'doubt') return ['triangle-alert', 'attention', 'Judge: ' + plural(doubts, 'doubt', 'doubts')];
  return ['circle-help', 'neutral', 'Not judged'];
}

function quote(text) {
  return el('q', 'board-verdict-quote', text);
}

function verdictButton(label, cls, onClick, opts) {
  const btn = document.createElement('button');
  btn.dataset.track = opts.track;
  btn.type = 'button';
  btn.className = 'board-verdict-btn ' + cls;
  btn.textContent = label;
  btn.addEventListener('click', function () { onClick(btn); });
  return btn;
}

async function looksFine(card, btn, block) {
  btn.disabled = true;
  try {
    const res = await terminalJsonApi(
      '/api/board/proof/' + encodeURIComponent(card.repo) + '/' + encodeURIComponent(card.proof_pr) + '/accept',
      { method: 'POST' },
    );
    card.verdict = res.verdict;
    block.replaceWith(verdictBlock(card));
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
  const line = el('div', 'board-verdict-head');
  line.dataset.tone = head[1];
  line.innerHTML = icon(head[0]);
  line.appendChild(el('span', '', head[2]));
  block.appendChild(line);
  const facts = verdictFacts(v);
  if (facts) block.appendChild(el('div', 'board-verdict-facts', facts));
  if (v.state === 'not_judged') {
    block.appendChild(el('p', 'board-verdict-reason', v.reason || 'no reason was recorded'));
  } else if (v.state === 'doubt') {
    (v.doubts || []).forEach(function (d) { block.appendChild(quote(d)); });
  } else if (v.summary) {
    block.appendChild(quote(v.summary));
  }
  if (v.state === 'doubt' && !v.accepted_at) {
    const actions = el('div', 'board-verdict-actions');
    actions.append(
      verdictButton('Open proof', 'button-tint',
        function (btn) { openProof(card, btn); }, { track: 'board.verdict-open-proof' }),
      verdictButton('Looks fine', 'button-tint',
        function (btn) { looksFine(card, btn, block); }, { track: 'board.verdict-looks-fine' }),
      verdictButton('File a fix', 'button-ghost',
        function () { openFixSheet(card); }, { track: 'board.verdict-file-fix' }),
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

// The pre-filled issue: the doubts quoted, where the proof is. Edited before filing.
export function fixDraft(card) {
  const v = card.verdict || {};
  const doubts = v.doubts || [];
  const first = doubts[0] || 'the proof judge raised a doubt';
  const title = ('Fix: ' + first).slice(0, TITLE_MAX);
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
      body: JSON.stringify({ repo: fixCard.repo, title: title, body: body }),
    });
    byId('proofFixDialog').close();
    toast('Issue filed on ' + res.repo);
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

export function openFixSheet(card) {
  const dialog = byId('proofFixDialog');
  if (!dialog) return;
  if (!wired) wire();
  fixCard = card;
  const draft = fixDraft(card);
  byId('proofFixRepo').textContent = card.repo;
  byId('proofFixTitle').value = draft.title;
  byId('proofFixBody').value = draft.body;
  if (!dialog.open) dialog.showModal();
  fitBody();
}
