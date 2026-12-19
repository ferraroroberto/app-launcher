/* The wait that lets a first subscribe succeed: register() resolves while the
 * push worker is still installing, and the Push API refuses a subscribe until a
 * worker is active. No imports, so plain Node can test it.
 */

export const WORKER_START_MESSAGE = 'The notification worker did not start.';

// 10 s: a first install fetches one small script; past that it is stuck, and a
// switch that spins longer reads as broken.
export const WORKER_START_MS = 10000;

// Resolves with the registration once its worker is active (`ready` is
// navigator.serviceWorker.ready); rejects with WORKER_START_MESSAGE otherwise.
export function activeRegistration(ready, timeoutMs = WORKER_START_MS) {
  let timer;
  const stuck = new Promise(function (_, reject) {
    timer = setTimeout(function () { reject(new Error(WORKER_START_MESSAGE)); }, timeoutMs);
  });
  return Promise.race([ready, stuck]).finally(function () { clearTimeout(timer); });
}
