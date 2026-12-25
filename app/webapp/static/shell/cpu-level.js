/* The header CPU number's colour: the worse of the server's sustained CPU
 * level (src/system_load.py) and the hub's verdict on the machine. A pure
 * function, pinned by tests/js/cpu_level.test.mjs. An unread CPU stays gray
 * whatever the verdict says, and an unread verdict never colours.
 */

export const HEALTH_TONES = { watch: 'attention', act: 'danger' };

const RANK = { normal: 0, attention: 1, danger: 2 };

export function headerLevel(cpuLevel, verdict) {
  if (!(cpuLevel in RANK)) return 'unknown';
  const tone = HEALTH_TONES[verdict];
  return tone && RANK[tone] > RANK[cpuLevel] ? tone : cpuLevel;
}
