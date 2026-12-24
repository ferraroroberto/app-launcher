/* Settings > Data structure: how the launcher's own databases are built.
 *
 * The rows and the sheet are the vendored data-structure's (GET /api/schema:
 * structure only, never a row of data). Read when Settings opens, never polled.
 */

import { els } from '../state.js';
import { jsonApi, writeClipboard } from '../api.js';
import { initDataStructure } from '../_vendored/data/data-structure/data-structure.js';

export function wireDataStructure() {
  if (!els.dataStructure) return;
  const structure = initDataStructure(els.dataStructure, {
    fetchJson: function (url) { return jsonApi(url); },
    // The host puts the plain-HTTP fallback inside the open sheet wherever
    // focus sits: the page behind a modal is inert and takes no selection.
    copyText: function (text) {
      return writeClipboard(text, { host: document.querySelector('.data-structure-sheet') });
    },
  });
  document.addEventListener('launcher:tab', function (e) {
    if (e.detail && e.detail.tab === 'settings') structure.refresh();
  });
}
