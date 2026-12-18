/* Autome service worker (HUD-320): Web Push only.
 *
 * No fetch handler, no caching, no offline mode, on purpose. The app has never
 * had a service worker, and one that caches would serve a stale index.html
 * pointing at bundles a deploy has already removed. This file shows a
 * notification and opens the app where it says, and nothing else.
 *
 * Payload: JSON {title, body, url}, url a path on this site like /gratitude.
 */

var DEFAULT_TITLE = 'Autome'
var DEFAULT_URL = '/'

/** A same-origin path, or null. Anything that isn't a plain "/path" (an
 *  absolute URL, "//host", "/\host", a javascript: URL) is refused, and so is
 *  any control character: the URL parser drops tabs and newlines, so
 *  "/\t/evil.example" would otherwise become "//evil.example". */
function safePath(url) {
  if (typeof url !== 'string') return null
  if (/[\u0000-\u001f\u007f]/.test(url)) return null
  if (url.charAt(0) !== '/' || url.charAt(1) === '/' || url.charAt(1) === '\\') return null
  try {
    var resolved = new URL(url, self.location.origin)
    if (resolved.origin !== self.location.origin) return null
    return resolved.pathname + resolved.search + resolved.hash
  } catch (e) {
    return null
  }
}

self.addEventListener('install', function () {
  self.skipWaiting()
})

self.addEventListener('activate', function (event) {
  event.waitUntil(self.clients.claim())
})

self.addEventListener('push', function (event) {
  var payload = {}
  try {
    payload = event.data ? event.data.json() : {}
  } catch (e) {
    payload = {}
  }
  if (!payload || typeof payload !== 'object') payload = {}
  var title = typeof payload.title === 'string' && payload.title ? payload.title : DEFAULT_TITLE
  var body = typeof payload.body === 'string' ? payload.body : ''
  var url = safePath(payload.url) || DEFAULT_URL
  event.waitUntil(self.registration.showNotification(title, {
    body: body,
    data: { url: url },
    icon: '/notification-icon.png',
  }))
})

self.addEventListener('notificationclick', function (event) {
  event.notification.close()
  var data = event.notification.data || {}
  var url = safePath(data.url) || DEFAULT_URL
  event.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(function (list) {
    for (var i = 0; i < list.length; i++) {
      var client = list[i]
      var sameOrigin = false
      try { sameOrigin = new URL(client.url).origin === self.location.origin } catch (e) { sameOrigin = false }
      if (!sameOrigin || !('focus' in client)) continue
      // navigate() rejects for a tab this worker doesn't control; open one.
      return client.focus().then(function (focused) {
        var c = focused || client
        return 'navigate' in c ? c.navigate(url) : c
      }).catch(function () {
        return self.clients.openWindow(url)
      })
    }
    return self.clients.openWindow(url)
  }))
})
