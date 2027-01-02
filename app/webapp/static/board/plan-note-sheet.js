/* A plan row's note sheet, opened from a row that carries a chief note, is
 * held or has no brief (chief-plan.js::planRow). A phone has no hover, so the note, free text
 * with figures in it (PR numbers, short hashes), is read here in full, wrapped.
 * The sheet shows the row's title, `repo#N`, model and status; a held row's
 * live state, reason and what clears it; why a brief-less row cannot start;
 * the note; and Open on GitHub when the
 * row links to an issue. Every value is text, never HTML.
 */

import { el } from '../widgets/dom-utils.js';
import { chip } from '../widgets/glance.js';

let wired = false;
let url = '';

function byId(id) { return document.getElementById(id); }

function wire() {
  const dialog = byId('planNoteDialog');
  byId('planNoteClose').addEventListener('click', function () { dialog.close(); });
  // A tap on the backdrop lands on the <dialog> itself, outside the card.
  dialog.addEventListener('click', function (ev) { if (ev.target === dialog) dialog.close(); });
  byId('planNoteOpen').addEventListener('click', function () {
    if (url) window.open(url, '_blank', 'noopener');
    dialog.close();
  });
  wired = true;
}

// The writer's release condition in words; a form this list lacks shows as written.
export function clearsText(clears) {
  if (clears === 'owner-check') return 'The needs-owner label is removed';
  if (clears === 'children') return 'Its child issues close; it never clears by itself';
  if (clears.indexOf('date:') === 0) return clears.slice(5) + ' is reached (UTC)';
  if (clears.indexOf('machine:') === 0) return clears.slice(8) + ' is online on Tailscale';
  return /#\d+$/.test(clears) ? clears + ' is closed or merged' : clears;
}

// A held row's labelled facts. A note the writer copied into `reason` is said once.
function holdNodes(hold, note) {
  const facts = [
    ['Now', hold.live],
    ['Why', hold.reason],
    ['Clears when', hold.clears ? clearsText(hold.clears) : ''],
    ['Note', note === hold.reason ? '' : note],
  ];
  const list = el('dl', 'plan-note-facts');
  facts.forEach(function (f) {
    if (f[1]) list.append(el('dt', '', f[0]), el('dd', 'plan-note-text', f[1]));
  });
  return list;
}

// `o`: { title, ref, model, status, tone, note, noBrief, hold, url }; `hold` is
// { live, reason, clears } on a held row, else null; `noBrief` is the reason a
// queued row cannot start, else ''.
export function openPlanNoteSheet(o) {
  const dialog = byId('planNoteDialog');
  if (!dialog) return;
  if (!wired) wire();
  url = o.url || '';
  byId('planNoteHeading').textContent = o.hold ? 'Held' : o.note ? 'Chief\'s note' : 'No brief';
  const nodes = [el('h3', 'plan-note-title', o.title)];
  const meta = el('div', 'plan-note-meta');
  if (o.ref && o.ref !== o.title) meta.appendChild(el('span', 'plan-note-ref', o.ref));
  if (o.model) meta.appendChild(el('span', 'plan-note-model', o.model.charAt(0).toUpperCase() + o.model.slice(1)));
  if (o.status) meta.appendChild(chip(o.status, o.tone || 'neutral', 'board-plan-chip'));
  nodes.push(meta);
  if (o.noBrief) nodes.push(el('p', 'plan-note-no-brief', o.noBrief));
  if (o.hold) nodes.push(holdNodes(o.hold, o.note));
  else if (o.note) nodes.push(el('p', 'plan-note-text', o.note));
  const body = byId('planNoteBody');
  body.replaceChildren.apply(body, nodes);
  byId('planNoteActions').hidden = !url;
  if (!dialog.open) dialog.showModal();
}
