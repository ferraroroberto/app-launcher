/* Settings › Security › Voice connector › Memory: the owner's standing notes
 * every voice assistant hears at the start of each conversation
 * (src/voice_connector/memory.py).
 *
 * The notes are the owner's own words to every assistant, so reading them
 * takes the passkey as changing them does (GET / POST
 * /api/voice-connector/memory, POST /api/voice-connector/memory/delete).
 * With a passkey token already held they load when the sheet opens; without
 * one the group offers Show notes, so opening the sheet never prompts.
 * Nothing polls.
 */

import { apiFailToast, toast } from '../api.js';
import { terminalJsonApi, terminalTokenAtHand } from '../shell/webauthn.js';

function byId(id) { return document.getElementById(id); }

function setStatus(text) {
  const status = byId('voiceConnectorMemoryStatus');
  if (!status) return;
  status.textContent = text;
  status.hidden = !text;
}

// Shown: the notes and the add field. Hidden: only Show notes.
function setOpen(open) {
  const show = byId('voiceConnectorMemoryShow');
  const edit = byId('voiceConnectorMemoryEdit');
  if (show) show.hidden = open;
  if (edit) edit.hidden = !open;
}

function noteRow(note, number) {
  const li = document.createElement('li');
  li.className = 'tunnel-row';
  const main = document.createElement('div');
  main.className = 'tunnel-row-main';
  const text = document.createElement('span');
  text.className = 'small';
  text.textContent = number + '. ' + note.text;
  main.appendChild(text);
  li.appendChild(main);
  const actions = document.createElement('div');
  actions.className = 'tunnel-row-actions';
  const del = document.createElement('button');
  del.type = 'button';
  del.className = 'icon-button';
  del.dataset.track = 'voice-connector.memory-delete';
  del.setAttribute('aria-label', 'Delete note ' + number);
  del.title = 'Delete note ' + number;
  del.innerHTML = '<svg class="icon" aria-hidden="true" focusable="false"><use href="#i-x"></use></svg>';
  del.addEventListener('click', function () { removeNote(note.id); });
  actions.appendChild(del);
  li.appendChild(actions);
  return li;
}

function render(res) {
  const list = byId('voiceConnectorMemory');
  if (!list) return;
  list.innerHTML = '';
  const notes = res.notes || [];
  notes.forEach(function (n, i) { list.appendChild(noteRow(n, i + 1)); });
  setStatus(notes.length
    ? notes.length + ' of ' + res.max_notes + ' notes.'
    : 'No notes yet. An assistant starts every conversation with what you add here.');
  setOpen(true);
}

async function load() {
  try {
    render(await terminalJsonApi('/api/voice-connector/memory'));
  } catch (exc) {
    setStatus('The notes could not be read.');
    apiFailToast('Voice notes could not be read', exc);
  }
}

// On sheet open: load when the passkey is already at hand, else offer Show notes.
export function refreshVoiceMemory() {
  if (!byId('voiceConnectorMemory')) return;
  if (terminalTokenAtHand()) {
    load();
    return;
  }
  const list = byId('voiceConnectorMemory');
  if (list) list.innerHTML = '';
  setStatus('');
  setOpen(false);
}

async function addNote() {
  const input = byId('voiceConnectorMemoryNew');
  const text = input ? input.value.trim() : '';
  if (!text) {
    toast('Write the note first.', 'error');
    return;
  }
  try {
    await terminalJsonApi('/api/voice-connector/memory', { method: 'POST', body: { text: text } });
    input.value = '';
    toast('Note saved. Every voice assistant hears it from the next conversation.', 'good');
  } catch (exc) {
    apiFailToast('Note not saved', exc);
  }
  await load();
}

async function removeNote(id) {
  try {
    await terminalJsonApi('/api/voice-connector/memory/delete', { method: 'POST', body: { id: id } });
    toast('Note deleted.', 'good');
  } catch (exc) {
    apiFailToast('Note not deleted', exc);
  }
  await load();
}

export function wireVoiceMemory() {
  const show = byId('voiceConnectorMemoryShow');
  if (show) show.addEventListener('click', load);
  const add = byId('voiceConnectorMemoryAdd');
  if (add) add.addEventListener('click', addNote);
  const input = byId('voiceConnectorMemoryNew');
  if (input) {
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); addNote(); }
    });
  }
}
