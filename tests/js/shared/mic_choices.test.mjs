// Unit pin for the microphone picker's device list (shared/mic-choices.js): the
// virtual entries Chrome adds are not listed twice, the device behind the default
// is marked, and blank names are told apart from named ones. Plain Node.
// Invoked by tests/unit/static_ui/test_mic_choices.py.

import assert from 'node:assert/strict';

const { labelsHidden, microphoneChoices } = await import('../../../app/webapp/static/shared/mic-choices.js');

const dev = (kind, deviceId, label, groupId) => ({ kind, deviceId, label, groupId });
const chrome = [
  dev('audioinput', 'default', 'Default - Headset', 'g-headset'),
  dev('audioinput', 'communications', 'Communications - Headset', 'g-headset'),
  dev('audioinput', 'id-headset', 'Headset', 'g-headset'),
  dev('audioinput', 'id-builtin', 'Built-in microphone', 'g-builtin'),
  dev('audiooutput', 'id-speaker', 'Speakers', 'g-builtin'),
];

assert.deepEqual(microphoneChoices(chrome), [
  { id: 'id-headset', label: 'Headset', isDefault: true },
  { id: 'id-builtin', label: 'Built-in microphone', isDefault: false },
], 'the virtual entries and the outputs are not listed; the default is marked');

// A browser with no virtual entries (Safari, Firefox) lists each input once, none marked.
assert.deepEqual(microphoneChoices([dev('audioinput', 'a', 'Mic A', 'x'), dev('audioinput', 'b', '', 'y')]), [
  { id: 'a', label: 'Mic A', isDefault: false },
  { id: 'b', label: 'Microphone 2', isDefault: false },
]);

assert.deepEqual(microphoneChoices([]), []);
assert.equal(labelsHidden([dev('audioinput', 'a', '', '')]), true, 'blank names mean the permission is not granted yet');
assert.equal(labelsHidden(chrome), false);
assert.equal(labelsHidden([dev('audiooutput', 'o', '', '')]), false, 'only inputs count');
assert.equal(labelsHidden([]), false);

console.log('ok');
