/* The session menus' Issue and Brief items: the issue a session works on, opened
 * on its repo's own host, and the brief a chief-dispatched lane was started
 * with, shown in the text viewer. Both menus build them from here; each passes
 * how to find its session and its own hooks. The server decides what there is to
 * show (`issue`, `issue_url` and `has_brief` on a sessions row).
 */

import { els } from '../state.js';
import { apiFailToast, sessionRoute } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { SESSION_COMMANDS } from '../shared/session-kinds.js';
import { openTextPreview } from '../widgets/lightbox.js';

async function openBrief(s, returnTo) {
  try {
    const got = await terminalJsonApi(sessionRoute(s.session_id, '/brief'));
    openTextPreview('Brief · ' + got.issue, got.text, 'markdown', returnTo);
    els.htmlViewerDownload.download = 'brief-' + got.issue.replace('#', '-') + '.md';
  } catch (exc) {
    apiFailToast('Could not open the brief', exc);
  }
}

// `get` returns the menu's session now (null when there is none), `kebab` the
// button that opened the menu, which takes the focus back from the viewer.
export function laneLinkItems(get, kebab, datasets) {
  // The menu paints each label once before any session is open.
  const issue = function () { const s = get(); return (s && s.issue) || ''; };
  return [
    {
      dataset: datasets.issue, glyph: 'external-link',
      label: function () { return 'Issue ' + issue(); },
      ariaLabel: function () { return 'Open issue ' + issue(); },
      hidden: function () { const s = get(); return !issue() || !s.issue_url; },
      onTap: function () { window.open(get().issue_url, '_blank', 'noopener,noreferrer'); },
    },
    Object.assign({}, SESSION_COMMANDS.brief, {
      dataset: datasets.brief,
      hidden: function () { const s = get(); return !s || !s.has_brief; },
      onTap: function () { openBrief(get(), kebab); },
    }),
  ];
}
