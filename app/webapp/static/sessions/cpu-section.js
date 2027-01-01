/* The folded CPU section of the Sessions card: the machine's CPU and its split
 * by owner. It draws the `cpu` of the header's own reading (system-load.js), so
 * the two always show one sample. The figures are the hub's; nothing is measured
 * or added up here. Open or folded lasts only as long as the page.
 */

const NAMES = { lane: 'Lanes', job: 'Jobs', app: 'Apps', other: 'Other', idle: 'Idle' };

const byId = function (id) { return document.getElementById(id); };

function shareText(percent) {
  return (percent > 0 && percent < 1 ? '<1' : Math.round(percent)) + '%';
}

function span(className, text) {
  const el = document.createElement('span');
  el.className = className;
  if (text) el.textContent = text;
  return el;
}

function ownerRow(owner) {
  const row = document.createElement('li');
  row.className = 'cpu-owner';
  const key = span('cpu-owner-key');
  key.dataset.owner = owner.id;
  row.append(key, span('cpu-owner-name', NAMES[owner.id]), span('cpu-owner-share', shareText(owner.percent)));
  return row;
}

function barPart(owner) {
  const part = span('');
  part.dataset.owner = owner.id;
  part.style.width = owner.percent + '%';
  return part;
}

export function renderCpu(cpu) {
  const known = !!cpu && cpu.state === 'ok';
  const owners = known ? cpu.owners : [];
  byId('cpuFoldLine').textContent = known ? cpu.percent + '% of this PC' : 'unknown';
  const bar = byId('cpuBar');
  bar.hidden = !known;
  bar.replaceChildren.apply(bar, owners.filter(function (o) { return o.id !== 'idle'; }).map(barPart));
  bar.setAttribute('aria-label', 'CPU by owner: ' + owners.map(function (o) {
    return NAMES[o.id] + ' ' + shareText(o.percent);
  }).join(', '));
  byId('cpuOwners').replaceChildren.apply(byId('cpuOwners'), owners.map(ownerRow));
  byId('cpuUnknown').hidden = known;
  byId('cpuUnknown').textContent = 'CPU figures are unknown: no reading from local-llm-hub.';
}
