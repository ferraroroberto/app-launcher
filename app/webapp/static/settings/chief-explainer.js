/* Settings › Chief › How the chief works: the loop, the live values, the voice
 * settings and where each is set, what the chief asks about and never does,
 * and the fixed rules.
 *
 * Every word and number comes from GET /api/config/chief-explainer, so this
 * module only lays it out. It reads while the sheet is open: on opening, and
 * after each save (fetchConfig), never on a timer.
 */

import { jsonApi } from '../api.js';
import { revealInCard } from '../widgets/dom-utils.js';

let generation = 0;
let openStep = '';

function byId(id) {
  return document.getElementById(id);
}

function listItem(child) {
  const li = document.createElement('li');
  li.append(child);
  return li;
}

function renderLoop(steps) {
  const list = byId('chiefLoop');
  const detail = byId('chiefLoopDetail');
  const buttons = [];
  function show() {
    const step = steps.find(function (s) { return s.id === openStep; });
    detail.hidden = !step;
    detail.textContent = step ? step.text : '';
    buttons.forEach(function (b) {
      b.setAttribute('aria-expanded', b.dataset.step === openStep ? 'true' : 'false');
    });
  }
  list.replaceChildren.apply(list, steps.map(function (step) {
    const b = document.createElement('button');
    b.dataset.track = 'chief.explain-step';
    b.type = 'button';
    b.className = 'button-ghost';
    b.textContent = step.label;
    b.dataset.step = step.id;
    b.setAttribute('aria-controls', detail.id);
    b.addEventListener('click', function () {
      openStep = openStep === step.id ? '' : step.id;
      show();
    });
    buttons.push(b);
    return listItem(b);
  }));
  show();
}

function renderNow(items) {
  const list = byId('chiefNow');
  list.replaceChildren.apply(list, items.map(function (item) {
    const b = document.createElement('button');
    b.dataset.track = 'chief.explain-value';
    b.type = 'button';
    b.className = 'chief-now-link';
    b.textContent = item.text;
    b.dataset.key = item.key;
    b.title = 'Go to this setting';
    b.addEventListener('click', function () { revealInCard(byId(item.setting)); });
    return listItem(b);
  }));
}

function renderLines(id, lines) {
  const list = byId(id);
  list.replaceChildren.apply(list, lines.map(function (line) {
    return listItem(document.createTextNode(line));
  }));
}

export async function refreshChiefExplainer() {
  const sheet = byId('chiefSheet');
  if (!sheet || !sheet.open) return;
  const mine = ++generation;
  let body = null;
  try {
    body = await jsonApi('/api/config/chief-explainer');
  } catch (exc) {
    console.warn('chief explainer not read', exc);
  }
  // A later read owns the panel.
  if (mine !== generation) return;
  // After a failed read the old values would pass as current, so they go.
  byId('chiefExplainer').hidden = !body;
  byId('chiefExplainerError').hidden = !!body;
  if (!body) return;
  renderLoop(body.steps);
  renderNow(body.now);
  renderLines('chiefVoice', (body.voice || []).map(function (item) {
    return item.text + ' (' + item.path + ')';
  }));
  renderLines('chiefAsks', body.asks);
  renderLines('chiefNever', body.never);
  renderLines('chiefRules', body.rules);
}
