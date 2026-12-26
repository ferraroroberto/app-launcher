/* Settings > This PC > Local hub: the switch for the local LLM hub, which reads
 * the PC health colour on the CPU number and speaks Read aloud, and its address. An empty address
 * leaves it to this machine's own answer; the server says which one is in use
 * and where it came from. The server checks the shape and asks the hub's
 * /healthz before it saves, so a refused address comes back with its reason and
 * nothing changes; this file shows that reason under the field and repaints the
 * stored address. A saved address applies at once.
 */
import { state } from '../state.js';
import { apiFailToast, jsonApi, toast } from '../api.js';
import { fetchConfig, wireConfigSwitch } from './claude-options.js';
import { setSwitch } from '../_vendored/controls/switch/switch.js';

function field() {
  return document.getElementById('llmHubUrl');
}

function showError(message) {
  const err = document.getElementById('llmHubUrlError');
  const input = field();
  if (err) {
    err.textContent = message || '';
    err.hidden = !message;
  }
  if (input) {
    if (message) input.setAttribute('aria-invalid', 'true');
    else input.removeAttribute('aria-invalid');
  }
}

// The server's `source` of the address in use, in the user's words.
const SOURCE_WORDS = {
  saved: 'saved here',
  env: 'from an environment variable',
  machine: "from this PC's endpoints file",
  default: 'the default',
};

// The row's value: where the hub is, or Off. A loopback address reads as
// "This PC": the list speaks the user's words, the sheet's field keeps the URL.
// An address that cannot be read is neither: it is not confirmed.
function summary(inUse) {
  if (inUse.source === 'off') return 'Off';
  const text = String(inUse.url || '').trim();
  if (!text) return 'Not confirmed';
  try {
    const at = new URL(text);
    return ['127.0.0.1', 'localhost', '[::1]'].includes(at.hostname) ? 'This PC' : at.host;
  } catch (_e) { return text; }
}

function inUseText(inUse) {
  if (inUse.source === 'off') return 'The hub is off. Read aloud uses the on-device voice.';
  if (!inUse.url) return 'Address not confirmed: ' + (inUse.reason || 'no reason given');
  return 'In use: '; // its address follows, as code
}

export function renderHubUrl(body, overFocus) {
  const url = (body && body.llm_hub_url) || '';
  const inUse = (body && body.llm_hub_in_use) || { url: '', source: 'unknown', reason: '' };
  document.querySelectorAll('[data-settings-value="hub"]').forEach(function (el) {
    el.textContent = el.title = summary(inUse);
  });
  const source = document.getElementById('llmHubSource');
  if (source) {
    source.textContent = inUseText(inUse);
    if (inUse.source !== 'off' && inUse.url) {
      const address = document.createElement('code');
      address.textContent = inUse.url;
      source.append(address, ' (' + (SOURCE_WORDS[inUse.source] || inUse.source) + ')');
    }
  }
  const toggle = document.getElementById('llmHubEnabledToggle');
  if (toggle && body) setSwitch(toggle, body.llm_hub_enabled !== false);
  const input = field();
  // Leave a field being typed in alone: a re-read must not overwrite it. A
  // save passes overFocus, as its field is locked and nothing can be typed.
  if (input && (overFocus || input !== document.activeElement)) input.value = url;
  const local = document.getElementById('llmHubUseLocal');
  if (local && body) {
    local.dataset.localUrl = body.llm_hub_local_url || '';
    local.dataset.localReason = body.llm_hub_local_reason || '';
  }
}

// An address the user gives also switches the hub on; clearing it leaves the switch.
async function save(value, message) {
  const input = field();
  const button = document.getElementById('llmHubUseLocal');
  showError('');
  if (input) input.disabled = true;
  if (button) button.disabled = true;
  let saved = false;
  try {
    await jsonApi('/api/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(value ? { llm_hub_url: value, llm_hub_enabled: true } : { llm_hub_url: '' }),
    });
    saved = true;
  } catch (exc) {
    showError((exc && exc.message) || 'Not saved. Check the address and try again.');
    apiFailToast('Hub not saved', exc);
  }
  if (saved) await fetchConfig().catch(function () {});
  // Put the stored address back before unlocking: a disabled field keeps focus
  // until the next frame, which a fast answer beats.
  renderHubUrl(state.config, true);
  if (input) input.disabled = false;
  if (button) button.disabled = false;
  if (saved) toast(message, 'good');
}

export function wireHubUrl() {
  const input = field();
  if (!input) return;
  // `change` fires once the field loses focus or on Enter, never per keystroke,
  // so a half-typed address is never checked. A refused one is put back.
  input.addEventListener('change', async function () {
    const value = input.value.trim();
    await save(value, value ? 'Local hub saved.' : 'Saved address cleared.');
  });
  wireConfigSwitch(document.getElementById('llmHubEnabledToggle'), 'llm_hub_enabled', {
    label: 'Local hub',
    // The address line and the row's value follow the switch.
    after: function () { fetchConfig().catch(function () {}); },
  });
  const local = document.getElementById('llmHubUseLocal');
  if (local) {
    local.addEventListener('click', async function () {
      const url = local.dataset.localUrl;
      if (!url) {
        showError(local.dataset.localReason || 'This PC has no hub address to fill in.');
        return;
      }
      input.value = url;
      await save(url, 'Local hub saved.');
    });
  }
}
