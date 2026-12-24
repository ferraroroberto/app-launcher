/* Text and links from data, put into the page so that they stay text and links.
 *
 * Escaping does not make a link safe: `javascript:...` holds no character that
 * HTML escapes, and it runs when the link is tapped. A link target from data
 * goes through safeUrl(), which looks at the scheme.
 *
 *   a.href = safeUrl(item.url);
 *   el.innerHTML = `<a href="${esc(safeUrl(item.url))}">${esc(item.title)}</a>`;
 *
 * The server half is src/safe_files/safe_markup.py.
 */

const SAFE_SCHEMES = ['http', 'https', 'mailto', 'tel'];
const ENTITIES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

// Text for between two tags or inside a quoted attribute; null and undefined are empty.
export function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, function (c) { return ENTITIES[c]; });
}

// The address when it is http, https, mailto, tel or relative, else `fallback`. Not escaped: inside
// a template string wrap it in esc().
export function safeUrl(value, fallback = '#') {
  // A browser drops tabs and line breaks anywhere, and control characters and spaces at the ends,
  // before it reads the scheme.
  const text = String(value ?? '').replace(/[\t\r\n]/g, '').replace(/^[\0- ]+|[\0- ]+$/g, '');
  const scheme = /^([a-z][a-z0-9+.-]*):/i.exec(text);
  if (!text || (scheme && !SAFE_SCHEMES.includes(scheme[1].toLowerCase()))) return fallback;
  return text;
}
