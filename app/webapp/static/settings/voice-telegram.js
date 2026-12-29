/* Settings › Security › Voice connector › Send to Telegram: the master switch
 * and one switch per configured chat, all off by default. While the master is
 * off the chat switches are disabled but still show each chat's own choice.
 * Rendered from GET /api/voice-connector by voice-connector.js, whose `send`
 * moves a switch through the passkey.
 */

import { switchEl } from '../_vendored/controls/switch/switch.js';

const KIND_WORDS = { group: 'Group', direct: 'Direct chat', channel: 'Channel' };

function chatRow(chat, enabled, send) {
  const li = document.createElement('li');
  li.className = 'tunnel-row';
  li.dataset.telegramChat = chat.id;
  const main = document.createElement('div');
  main.className = 'tunnel-row-main';
  const title = document.createElement('div');
  title.className = 'tunnel-row-title';
  const name = document.createElement('strong');
  name.textContent = chat.name;
  title.appendChild(name);
  const kind = document.createElement('span');
  kind.className = 'muted small';
  kind.textContent = KIND_WORDS[chat.kind] || '';
  main.append(title, kind);
  const actions = document.createElement('div');
  actions.className = 'tunnel-row-actions';
  const sw = switchEl(chat.on, {
    label: 'Send to ' + chat.name,
    onToggle: function (next) { send('telegram:' + chat.id, next, chat.name); },
  });
  sw.disabled = !enabled;
  sw.dataset.track = 'voice-connector.telegram-chat';
  actions.appendChild(sw);
  li.append(main, actions);
  return li;
}

export function renderVoiceTelegram(telegram, send) {
  const holder = document.getElementById('voiceConnectorTelegram');
  const list = document.getElementById('voiceConnectorTelegramChats');
  if (!holder || !list) return;
  const t = telegram || { enabled: false, chats: [] };
  const master = switchEl(t.enabled, {
    label: 'Send to Telegram',
    onToggle: function (next) { send('telegram', next, 'Send to Telegram'); },
  });
  master.dataset.track = 'voice-connector.telegram';
  holder.replaceChildren(master);
  list.replaceChildren(...t.chats.map(function (chat) { return chatRow(chat, t.enabled, send); }));
  list.hidden = t.chats.length === 0;
  const empty = document.getElementById('voiceConnectorTelegramEmpty');
  if (empty) empty.hidden = t.chats.length > 0;
}
