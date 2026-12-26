# Board notifications (web push)

The installed launcher app can show Board events as notifications on the phone's lock screen, with the app closed. A tap opens the matching Board card. Nothing is sent until a device turns it on.

## Turning it on

Settings › Notifications › **This device**. The browser asks for permission, then the device subscribes and four switches appear, each saved for this device alone and honoured by the server:

| Switch | Default | Sent when | A tap opens |
|---|---|---|---|
| Chief questions | on | the chief's plan gains a question nobody has answered | the Chief's plan card |
| Your session needs you | on | a session card lands in Your turn (stalled, awaiting a decision, awaiting input) | that session's card |
| Job or pipeline failed | on | a Job run fails or is not confirmed, or a nightly CI run turns red | the PRs and Jobs lane |
| Lane merged | off | a chief queue row turns `merged` | the Chief's plan card |

**Quiet hours** (on, 23:00 to 06:30 on the PC's clock) hold every push for this device and deliver it when the window ends. A kind listed in the device's `urgent` set rings through at once. Under the Quiet hours switch, while it is on, Chief questions, Your session needs you, Job or pipeline failed and Lane merged each have an **Urgent** switch (off by default) that adds the kind to that set or removes it; it is saved for this device alone and read back when Settings opens. Tunnel switched on has no Urgent switch, so it is held like any other push.

The Lite app has the same notification rows. `tests/unit/repo/test_notification_parity.py` compares both apps' Settings markup and fails on any difference it does not declare.

Changing a switch takes the passkey, like the other private routes. A device that cannot receive push sees why instead of switches: the app not opened over HTTPS, an iPhone outside the Home Screen app, a browser without push, or notifications blocked.

## iPhone

Web push works on iPhone only for the app added to the Home Screen (Share › Add to Home Screen) and opened from there, on iOS 16.4 or later. In Safari itself Settings shows the reason and no switch.

## How it works

- **Keys and devices.** On the first status read the canonical instance makes a VAPID key pair and keeps it, with every subscribed device and its switches, in `config/web_push.json` (gitignored, in the migrate list). Nothing secret is committed, and no two installs share a key.
- **Once per event.** `webapp/web-push-state.json` keeps the event keys already sent and the pushes held for quiet hours, so a restart or a second process never repeats one.
- **Where events come from.** Job failures are pushed by the Job's own executor where the failure is decided (`src/notifications.py`); a red nightly by the CI sweep that first sees it (`src/chief/events/ci_failed.py`, which runs while a Board is open). The webapp's `app/webapp/web_push_watch.py` beats every 30 s: it re-reads the chief's plan only when its file changed, joins the live sessions the way the Board does only while some device has Your session needs you on, and delivers held pushes. A restart records the merged rows and Your turn cards it finds instead of pushing them again.
- **Only the installed launcher sends.** Every send checks `canonical_instance()` in `src/instance_role.py`, so a worktree or the gate's disposable webapp sends nothing, makes no key pair and tells Settings why.
- **The service worker** is `/push-sw.js`, served at the root so its scope is the whole app. It handles `push` and `notificationclick` only: no fetch handler and no Cache Storage, so asset versioning is unaffected. The page subscribes only once the worker is active (`settings/push-worker.js` waits on `serviceWorker.ready`, up to 10 s), since `register()` resolves while a first install is still running and the Push API refuses a subscribe before that; a worker that never starts reads "The notification worker did not start." and each failing step logs to the console as `[web-push] <step> failed`.
- **Delivery.** The message is encrypted to the device's keys (RFC 8291, `aes128gcm`) and signed with the VAPID key (RFC 8292) using the `cryptography` package. A push the service refuses is logged; a subscription it reports gone (HTTP 404 or 410) is dropped. The text shows on a lock screen, so it carries titles and one-line summaries only, never output or tokens.

## What the usage log counts

Besides taps, the [usage log](../setup/features.md) records outcomes, as constant ids with no content: `push.subscribed` and `push.unsubscribed` once the server confirms the This device switch (a refused or failed attempt records nothing, and neither does the silent re-subscribe that heals a subscription the server dropped), and `push.open.<kind>` for a page opened from a tapped notification (`chief_question`, `session_needs_you`, `job_failed` or `lane_merged`; bare `push.open` when no kind came with it). The service worker marks the address it opens with `from=push&kind=<kind>` and the page strips both at boot. The Board likewise records `board.digest-shown` once per digest morning and `board.verdict-shown` once per card when the overnight card or a proof verdict is first drawn on a visible Board; a verdict in a folded lane counts when the lane unfolds, and each device keeps what it already counted in its own storage. These ids match the Lite app's.
