/* The microphones a person can pick for one take, from what
 * `navigator.mediaDevices.enumerateDevices()` returned. Pure: no DOM, no browser.
 */

// Chrome adds two virtual entries that repeat a real device under another id.
const VIRTUAL_IDS = ['default', 'communications'];

// True when the browser has not yet shown device names: a name is readable only
// once the microphone permission was granted for this page.
export function labelsHidden(devices) {
  const inputs = devices.filter(function (dev) { return dev.kind === 'audioinput'; });
  return inputs.length > 0 && inputs.some(function (dev) { return !dev.label; });
}

// The real microphones, in the browser's order, as `{ id, label, isDefault }`.
// A real device shares its `groupId` with the virtual 'default' entry when it is
// what the browser records from without a choice, so it is marked, not listed twice.
export function microphoneChoices(devices) {
  const inputs = devices.filter(function (dev) { return dev.kind === 'audioinput'; });
  const dflt = inputs.filter(function (dev) { return dev.deviceId === 'default'; })[0];
  const real = inputs.filter(function (dev) { return VIRTUAL_IDS.indexOf(dev.deviceId) < 0 && dev.deviceId; });
  return real.map(function (dev, i) {
    return {
      id: dev.deviceId,
      label: dev.label || 'Microphone ' + (i + 1),
      isDefault: !!dflt && !!dev.groupId && dev.groupId === dflt.groupId,
    };
  });
}
