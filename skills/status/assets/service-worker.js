"use strict";
importScripts("./notification-worker.js");
// The page shell always comes from the Status service, which answers an unchanged file with 304. The cache is read
// only when the service cannot be reached, so a page never runs code from an earlier deployment while the service
// is up. Workers before v3 answered from the cache first: the first visit after a deployment ran the code of the
// visit before it, however old, and on 2026-12-13 six approvals from such a page were recorded and never sent.
const scope = self.registration.scope;
const prefix = "status-review-", suffix = "-" + new URL(scope).pathname;
const cacheName = prefix + "v3" + suffix;
const shell = ["", "tokens.css","style.css","review.css","controls.js","reading.js","asks.js","review.js","selection_messages.js",
  "notifications.js","status-notifications.js","icon-180.png","icon-512.png"];
const addresses = shell.map(name => new URL(name, scope).href);
self.addEventListener("install", event => {
  event.waitUntil(caches.open(cacheName)
    .then(cache => cache.addAll(addresses.map(address => new Request(address, {cache: "reload"}))))
    .then(() => self.skipWaiting()));
});
self.addEventListener("activate", event => event.waitUntil((async () => {
  const earlier = (await caches.keys()).filter(name => name.startsWith(prefix) && name.endsWith(suffix) && name !== cacheName);
  await Promise.all(earlier.map(name => caches.delete(name)));
  await self.clients.claim();
  // A page opened under a cache-first worker is running that worker's cached code: load the deployed code into it.
  if (!earlier.length) return;
  for (const client of await self.clients.matchAll({type: "window"})) client.navigate(client.url).catch(() => {});
})()));
self.addEventListener("fetch", event => {
  if (event.request.method !== "GET" || !addresses.includes(event.request.url)) return;
  event.respondWith(fetch(event.request).then(response => {
    if (response.ok) {
      const copy = response.clone();
      event.waitUntil(caches.open(cacheName).then(cache => cache.put(event.request, copy)).catch(() => {}));
    }
    return response;
  }, async failure => (await (await caches.open(cacheName)).match(event.request)) || Promise.reject(failure)));
});
