/* Everything a snapshot holds, read through the GET routes the Chat pane
 * already uses: every transcript page back to the file's start, the full text
 * of each capped message, and the images' bytes. Nothing is stored server-side.
 *
 * Only the conversation is kept: prompts, replies, and what Chat still shows
 * with its steps hidden (a question, a plan, a file sent to the owner). Tool
 * calls, their results, thinking and harness entries never reach the file.
 */

import { apiRaw, sessionRoute } from '../api.js';
import { ensureTerminalToken, terminalJsonApi } from '../shell/webauthn.js';
import { mergeFiles } from '../chat/chat-outbox.js';
import { isPlan, isQuestion } from '../chat/transcript-decisions.js';
import { isSentFile } from '../chat/transcript-media.js';
import { isTurn } from '../chat/transcript-render.js';
import { pairOutcomes } from './snapshot-model.js';

// The route's own ceiling on conversation turns per page.
const PAGE_LIMIT = 100;
const IMAGE_TYPE = /^image\/(png|jpeg|gif|webp)$/;

const REASON = {
  no_transcript: 'This session has no transcript to read yet',
  session_not_found: 'This session is no longer running',
  session_host_unreachable: 'The session host is not answering',
  unsupported_agent: 'Transcript not supported for this agent yet',
  read_failed: 'Couldn’t read the transcript',
};

// Thrown when the sheet closed mid-read: nothing to report.
export class SnapshotCancelled extends Error {}

function check(alive) {
  if (!alive()) throw new SnapshotCancelled();
}

// Every page, oldest first. A page that cannot be read fails the whole
// snapshot: a file that silently starts halfway would read as complete.
async function readPages(sid, alive, progress) {
  let before = null;
  let first = null;
  let entries = [];
  for (;;) {
    const q = new URLSearchParams({ limit: String(PAGE_LIMIT) });
    if (before != null) q.set('before', String(before));
    const body = await terminalJsonApi(sessionRoute(sid, '/transcript?' + q.toString()));
    check(alive);
    if (!body || !body.available) {
      throw new Error(REASON[body && body.reason] || REASON.read_failed);
    }
    if (first && body.log_id !== first.log_id) {
      throw new Error('The conversation moved to another file while it was read');
    }
    first = first || body;
    entries = (body.entries || []).concat(entries);
    progress('Reading the conversation: ' + entries.filter(isTurn).length + ' messages');
    if (body.next_cursor == null) break;
    if (before != null && body.next_cursor >= before) {
      throw new Error('The transcript stopped paging before its start');
    }
    before = body.next_cursor;
  }
  return { entries: entries, newest: first };
}

function isConversation(e) {
  return isTurn(e) || isQuestion(e) || isPlan(e) || (!e.sidechain && isSentFile(e));
}

// A capped message's whole text. One that cannot be read stays capped, says
// so in the file, and is counted for the sheet.
async function readFullTexts(sid, entries, alive, progress) {
  let cut = entries.filter(function (e) { return e.plan_truncated; }).length;
  const capped = entries.filter(function (e) { return isTurn(e) && e.truncated; });
  for (let i = 0; i < capped.length; i++) {
    const e = capped[i];
    progress('Reading long messages: ' + (i + 1) + ' of ' + capped.length);
    let body = null;
    if (e.offset != null) {
      body = await terminalJsonApi(
        sessionRoute(sid, '/transcript/entry?offset=' + encodeURIComponent(e.offset))
      ).catch(function () { return null; });
      check(alive);
    }
    if (body && body.available) {
      e.text = body.text || '';
      e.truncated = !!body.truncated;
    }
    if (e.truncated) cut++;
  }
  return cut;
}

function dataUrl(blob) {
  return new Promise(function (resolve, reject) {
    const reader = new FileReader();
    reader.onload = function () { resolve(String(reader.result)); };
    reader.onerror = function () { reject(reader.error); };
    reader.readAsDataURL(blob);
  });
}

async function readImage(url) {
  try {
    const res = await apiRaw(url, { terminalToken: await ensureTerminalToken() });
    if (!res.ok) throw new Error('status ' + res.status);
    const blob = await res.blob();
    if (!IMAGE_TYPE.test(blob.type)) throw new Error('not an image: ' + blob.type);
    return await dataUrl(blob);
  } catch (exc) {
    console.warn('snapshot image failed', exc);
    return null;
  }
}

// Where each image of one entry is read from: a message's own, a file the
// agent posted, or a file it sent.
function imageUrls(sid, e) {
  if (e.kind === 'file') {
    return e.file.kind === 'image'
      ? [sessionRoute(sid, '/outbox/' + encodeURIComponent(e.file.id))] : [];
  }
  if (isSentFile(e)) {
    return e.sent_files.filter(function (f) { return f.kind === 'image'; }).map(function (f) {
      return sessionRoute(sid, '/transcript/file?offset=' + f.offset + '&n=' + f.n);
    });
  }
  return (e.images || []).map(function (ref) {
    return sessionRoute(sid, '/transcript/image?offset=' + ref.offset + '&n=' + ref.n);
  });
}

// Each entry gains `snapImages`: one data URL per image, null for one that
// could not be read.
async function readImages(sid, entries, alive, progress) {
  const wanted = entries.map(function (e) { return imageUrls(sid, e); });
  const total = wanted.reduce(function (sum, urls) { return sum + urls.length; }, 0);
  let done = 0;
  let failed = 0;
  for (let i = 0; i < entries.length; i++) {
    const got = [];
    for (let j = 0; j < wanted[i].length; j++) {
      progress('Reading images: ' + (++done) + ' of ' + total);
      const url = await readImage(wanted[i][j]);
      check(alive);
      if (!url) failed++;
      got.push(url);
    }
    if (got.length) entries[i].snapImages = got;
  }
  return failed;
}

// `alive()` goes false when the reader closed the sheet; `progress(text)`
// says what is being read. Returns the conversation, oldest first, and what
// could not be read in full.
export async function readConversation(sid, alive, progress) {
  const read = await readPages(sid, alive, progress);
  const files = (read.newest.outbox || []).filter(function (f) { return f && f.id; })
    .map(function (f) { return { kind: 'file', timestamp: f.timestamp, file: f }; });
  const entries = mergeFiles(pairOutcomes(read.entries).filter(isConversation), files)
    .map(function (e) { return Object.assign({}, e); });
  const cutMessages = await readFullTexts(sid, entries, alive, progress);
  const lostImages = await readImages(sid, entries, alive, progress);
  return {
    entries: entries,
    toolErrors: read.newest.tool_errors || 'reported',
    // The server answered from its last good build, not from the file now.
    stale: !!read.newest.stale,
    cutMessages: cutMessages,
    lostImages: lostImages,
  };
}
