/* A Done row's menu: Open pull request goes to GitHub (the row's own tap opens
 * the issue); Open proof report opens the merged UI PR's stored walkthrough,
 * while a "no proof" chip says the PR declared a UI diff shipped without one.
 * The server decides which (card.proof: 'available' | 'missing', card.proof_pr,
 * card.pr_url); a row with neither offers no report.
 * The report is fetched on tap, behind the passkey gate, and shown in the
 * sandboxed HTML viewer (no script, no network): it holds real-app screenshots
 * and never touches GitHub.
 */

import { api, apiFailToast, authHeaders } from '../api.js';
import { ensureTerminalToken } from '../shell/webauthn.js';
import { openTextPreview } from '../widgets/lightbox.js';
import { ACTION_ROW_MENU } from '../widgets/action-rows.js';
import { createRowMenu } from '../_vendored/controls/row-menu/row-menu.js';
import { chip } from '../widgets/glance.js';
import { canSaveAsPlaybook, saveAsPlaybook } from './playbooks/playbooks.js';

// The row's meta-line chips: "no proof" when a UI PR shipped without a report,
// "Not planned" for an issue closed as not planned; none for any other state.
export function proofGapChips(card) {
  const chips = [];
  if (card.not_planned) chips.push(chip('Not planned', 'neutral', 'board-done-not-planned'));
  if (card.proof === 'missing') chips.push(chip('no proof', 'attention', 'board-proof-none'));
  return chips;
}

export async function openProof(card, btn) {
  btn.disabled = true;
  try {
    const tt = await ensureTerminalToken();
    const res = await api(
      '/api/board/proof/' + encodeURIComponent(card.repo) + '/' + encodeURIComponent(card.proof_pr),
      { headers: authHeaders({ terminalToken: tt }) },
    );
    if (!res.ok) {
      throw new Error(res.status === 404 ? 'no proof report is stored for that PR' : 'status ' + res.status);
    }
    // Named as the store names it; the viewer's Download saves it under that name.
    openTextPreview(card.repo + '-' + card.proof_pr + '.html', await res.text(), 'html', btn);
  } catch (exc) {
    apiFailToast('Could not open the proof report', exc);
  } finally {
    btn.disabled = false;
  }
}

// One menu for every Done row, today's and the earlier days'.
const doneMenu = createRowMenu({ className: 'project-menu', placement: ACTION_ROW_MENU });

// Whether the row has anything to put behind a kebab.
export function hasDoneActions(card) {
  return !!card.pr_url || card.proof === 'available' || canSaveAsPlaybook(card);
}

export function attachDoneMenu(card, kebab) {
  doneMenu.attach(card.repo + '#' + card.number, kebab, [
    {
      dataset: { item: 'board-done-pr', track: 'board.done-pr' }, glyph: 'git-pull-request',
      label: 'Open pull request', ariaLabel: 'Open PR #' + card.pr + ' on GitHub',
      hidden: !card.pr_url,
      onTap: function () { window.open(card.pr_url, '_blank', 'noopener'); },
    },
    {
      dataset: { item: 'board-done-proof', track: 'board.done-proof' }, glyph: 'file-text',
      label: 'Open proof report',
      ariaLabel: 'Open the proof report for ' + card.repo + ' PR #' + card.proof_pr,
      hidden: card.proof !== 'available',
      onTap: function () { openProof(card, kebab); },
    },
    {
      dataset: { item: 'board-done-playbook', track: 'board.done-playbook' }, glyph: 'save',
      label: 'Save as playbook…',
      ariaLabel: 'Save the brief of ' + card.repo + ' #' + card.number + ' as a playbook',
      hidden: !canSaveAsPlaybook(card),
      onTap: function () { saveAsPlaybook(card, kebab); },
    },
  ]).dataset.surface = 'board.done-menu';
}

// Called once every Done row of a render is built (row-menu endRender).
export function endDoneMenuRender() { doneMenu.endRender(); }
