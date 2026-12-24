/* The session overlay bar's model chip: names the session's model and, for an
 * agent with an in-session switch, opens the model picker. A pick goes to
 * POST /api/claude-code/sessions/<sid>/model, which refuses what it can at
 * once and otherwise accepts the switch as a job and replies. In the
 * background the server types the agent's own /model for that session only
 * (new sessions keep the owner's default), answers Claude Code's "Switch
 * model?" dialog, and waits for the agent to report the new model.
 *
 * The job rides on the session's row (`model_switch`), which the open view
 * already re-reads, so the chip follows it and a reload shows the same state.
 * The chip changes model only on the agent's report, never optimistically:
 * a switch the server could not confirm leaves the old model showing and
 * says why.
 */

import { els, state } from '../state.js';
import { apiFailToast, sessionRoute, toast } from '../api.js';
import { terminalJsonApi } from '../shell/webauthn.js';
import { bindLongPressHint } from '../widgets/long-press-hint.js';
import { modelChoices, modelPickRow, modelValueForLabel } from '../shared/model-choices.js';
import { startPoll } from '../_vendored/data/poll/poll.js';

// Agents with an in-session /model the server can drive, and what the switch
// does there, shown on the sheet (each agent's own wording, probed live).
const SWITCH_NOTES = {
  claude: 'Claude switches for this session only and re-reads the whole conversation on the new model.',
  codex: 'Codex switches for this session only.',
};
const AGENT_NAMES = {
  pi: 'Pi', copilot: 'Copilot', grok: 'Grok', antigravity: 'Antigravity', agy: 'Antigravity',
};

// How often the chip re-reads the session's row while a switch is under way.
const FOLLOW_MS = 2000;
// A row read before the server stored the job can still arrive after the
// reply: that long, a missing job is not yet a finished one.
const GRACE_MS = 4000;

// A switch this page asked for that the server has not taken (or refused):
// { sid, phase: 'switching' | 'unconfirmed', target, reason }.
let pending = null;
// The accepted switch this page follows to its end, so it can say how it
// ended: { sid, key, target, at, seen, announced }.
let watch = null;
let followPoll = null;
let refreshRow = null;

// The open view's way to re-read its session's row now (session-overlay.js).
export function setModelSwitchRefresh(fn) {
  refreshRow = fn;
}

function agentOf(s) {
  return String((s && s.agent) || 'claude').toLowerCase();
}

function viewSession() {
  return state.sessionView ? state.sessionView.session : null;
}

// Why this session's chip can't switch, or null when it can.
export function modelSwitchReason(s) {
  const agent = agentOf(s);
  if (!SWITCH_NOTES[agent]) {
    return (AGENT_NAMES[agent] || 'This agent') + " can't switch model inside a session";
  }
  if (s && s.kind === 'remote') {
    return 'Detached session: switch the model with /model in the PC console';
  }
  return null;
}

// The job states the server has not settled yet.
const UNDER_WAY = { received: true, running: true };

function jobUnderWay(session) {
  const job = session && session.model_switch;
  return !!job && UNDER_WAY[job.state] === true;
}

function followSwitch() {
  if (!followPoll) {
    followPoll = startPoll(function () {
      if (refreshRow) refreshRow();
    }, FOLLOW_MS, {
      activeWhile: function () {
        const s = viewSession();
        return !!(pending && pending.phase === 'switching') || (!!s && jobUnderWay(s)) ||
          (!!watch && !watch.seen);
      },
    });
  }
  followPoll.kick();
}

// What the chip shows for `session` now: { phase, target, reason } or null.
// The server's job is the truth once it is on the row; this page's own
// request covers the gap before it, and says how a switch it followed ended.
function currentSwitch(session, model) {
  const sid = session && session.session_id;
  if (pending && pending.sid === sid) {
    if (pending.phase !== 'unconfirmed' || model !== pending.target) return pending;
    pending = null; // the agent reported it after all
  }
  const job = session && session.model_switch;
  if (watch && watch.sid !== sid) watch = null;
  if (job) return jobSwitch(session, job, model);
  if (!watch) return null;
  if (model === watch.target) {
    toast('Switched to ' + model, '', { icon: 'circle-check' });
    watch = null;
  } else if (!watch.seen && Date.now() - watch.at < GRACE_MS) {
    return { phase: 'switching', target: watch.target, reason: '' };
  } else {
    watch = null;
  }
  return null;
}

function jobSwitch(session, job, model) {
  if (!watch || watch.key !== job.key) {
    watch = { sid: session.session_id, key: job.key, target: job.label, at: Date.now(),
      seen: true, announced: !jobUnderWay(session) };
  }
  watch.seen = true;
  if (jobUnderWay(session)) {
    followSwitch();
    return { phase: 'switching', target: job.label, reason: '' };
  }
  if (model === job.label) return null; // the agent reported it after all
  const reason = job.reason || job.detail || 'the agent did not report it';
  if (!watch.announced) {
    watch.announced = true;
    toast('Switch to ' + job.label + ' not confirmed: ' + reason, 'error');
  }
  return { phase: 'unconfirmed', target: job.label, reason: reason };
}

function chipTitle(model, mine, reason) {
  if (mine && mine.phase === 'switching') return 'Switching to ' + mine.target + '…';
  if (mine) return 'Switch to ' + mine.target + ' not confirmed: ' + mine.reason;
  if (reason) return 'Model: ' + model + '. ' + reason;
  return 'Model: ' + model + '. Tap to switch';
}

// Paint the chip for `session`: its model, and whether a tap can switch it.
export function renderModelChip(session) {
  const chip = els.terminalModel;
  if (!chip) return;
  const model = String((session && session.model) || '').trim();
  const mine = currentSwitch(session, model);
  (els.terminalModelLabel || chip).textContent = model;
  chip.hidden = !model;
  if (mine) chip.dataset.switch = mine.phase;
  else delete chip.dataset.switch;
  chip.setAttribute('aria-busy', String(!!mine && mine.phase === 'switching'));
  if (!model) {
    chip.removeAttribute('title');
    chip.removeAttribute('aria-label');
    return;
  }
  const reason = modelSwitchReason(session);
  if (reason) chip.setAttribute('aria-disabled', 'true');
  else chip.removeAttribute('aria-disabled');
  chip.title = chipTitle(model, mine, reason);
  chip.setAttribute('aria-label', chip.title);
}

// The session the open sheet picks for.
let picking = null;

// The catalog comes with /api/config, which a session's row can paint ahead
// of: until it lands the sheet says so and offers nothing, never a part of
// the list.
function fillModelPicker() {
  const s = picking;
  const agent = agentOf(s);
  const ready = !!state.config;
  // The session reports its model by label; its own model is the running one.
  const own = modelValueForLabel(agent, state.config, String(s.model || ''));
  const choices = ready ? modelChoices(agent, state.config, own) : [];
  els.modelSwitchSheetNote.textContent = ready ? SWITCH_NOTES[agent] : 'Loading models…';
  els.modelSwitchList.replaceChildren.apply(
    els.modelSwitchList,
    choices.map(function (m) {
      return modelPickRow(m, {
        own: own,
        current: own,
        track: 'session.model-pick',
        onPick: function (choice) {
          els.modelSwitchSheet.close();
          if (choice.value !== own) switchModel(s, choice);
        },
      });
    }),
  );
}

// Boot calls this once the config is in, for a sheet opened before it.
export function redrawModelPicker() {
  if (els.modelSwitchSheet && els.modelSwitchSheet.open) fillModelPicker();
}

function openModelPicker(s) {
  const sheet = els.modelSwitchSheet;
  if (!sheet) return;
  picking = s;
  fillModelPicker();
  if (!sheet.open) sheet.showModal();
}

function repaintIfShowing(sid) {
  const s = viewSession();
  if (s && s.session_id === sid) renderModelChip(s);
}

async function switchModel(s, m) {
  const sid = s.session_id;
  pending = { sid: sid, phase: 'switching', target: m.label, reason: '' };
  watch = null;
  repaintIfShowing(sid);
  toast('Switching to ' + m.label + '…');
  let res;
  try {
    res = await terminalJsonApi(sessionRoute(sid, '/model'), {
      method: 'POST',
      body: { model: m.id, key: crypto.randomUUID() },
    });
  } catch (exc) {
    pending = { sid: sid, phase: 'unconfirmed', target: m.label,
      reason: (exc && exc.message) || 'the switch failed' };
    repaintIfShowing(sid);
    apiFailToast('Switch to ' + m.label + ' failed', exc);
    return;
  }
  // Accepted: the server types the switch now. The row's job takes over from
  // here; until a read shows it, the reply's own copy keeps the chip switching.
  pending = null;
  const job = res.job;
  s.model_switch = job;
  watch = { sid: sid, key: job.key, target: job.label, at: Date.now(), seen: false, announced: false };
  repaintIfShowing(sid);
  followSwitch();
}

export function wireModelChip() {
  const chip = els.terminalModel;
  if (!chip) return;
  bindLongPressHint(chip);
  chip.addEventListener('click', function () {
    const s = viewSession();
    if (!s) return;
    const reason = modelSwitchReason(s);
    if (reason) {
      toast(reason, '', { icon: 'info' });
      return;
    }
    if (pending && pending.sid === s.session_id && pending.phase === 'switching') {
      toast('Switching to ' + pending.target + '…');
      return;
    }
    if (jobUnderWay(s)) {
      toast('Switching to ' + s.model_switch.label + '…');
      return;
    }
    openModelPicker(s);
  });
  [els.modelSwitchSheetClose, els.modelSwitchSheetDone].forEach(function (b) {
    if (b) b.addEventListener('click', function () { els.modelSwitchSheet.close(); });
  });
  if (els.modelSwitchSheet) {
    els.modelSwitchSheet.addEventListener('click', function (ev) {
      if (ev.target === els.modelSwitchSheet) els.modelSwitchSheet.close();
    });
  }
}
