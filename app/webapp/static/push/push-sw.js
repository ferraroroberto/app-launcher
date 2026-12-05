/* The push service worker: it shows a Board notification and opens its card.
 *
 * It handles push and notificationclick and nothing else. With no fetch
 * handler and no Cache Storage it never stands between the page and the
 * network, so asset versioning works exactly as without it. Served at
 * /push-sw.js so its scope is the whole app.
 */

self.addEventListener('push', function (event) {
  let data = {};
  try {
    data = event.data ? event.data.json() : {};
  } catch (_) {
    data = { title: 'Board', body: event.data ? event.data.text() : '' };
  }
  event.waitUntil(self.registration.showNotification(data.title || 'Board', {
    body: data.body || '',
    tag: data.tag || undefined,
    icon: '/static/icon-192.png',
    badge: '/static/icon-192.png',
    data: { url: data.url || '/' },
  }));
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  const target = new URL((event.notification.data && event.notification.data.url) || '/', self.location.origin);
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (wins) {
    // An open app window navigates to the card, so the deep link boots fresh;
    // a window this worker does not control cannot be navigated, so a new one opens.
    const win = wins.find(function (w) { return new URL(w.url).origin === target.origin; });
    if (!win || !('navigate' in win)) return self.clients.openWindow(target.href);
    return win.focus()
      .then(function () { return win.navigate(target.href); })
      .catch(function () { return self.clients.openWindow(target.href); });
  }));
});
