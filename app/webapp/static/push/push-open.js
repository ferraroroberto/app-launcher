/* Counts a page opened from a notification tap, by the notification's kind
 * (KIND_* in src/web_push). Loaded only when the address carried the marker.
 */

import { usage } from '../shell/usage.js';

export function trackPushOpen(kind) {
  switch (kind) {
    case 'chief_question': usage.track('push.open.chief_question'); break;
    case 'session_needs_you': usage.track('push.open.session_needs_you'); break;
    case 'job_failed': usage.track('push.open.job_failed'); break;
    case 'lane_merged': usage.track('push.open.lane_merged'); break;
    case 'tunnel_on': usage.track('push.open.tunnel_on'); break;
    default: usage.track('push.open');
  }
}
