"use strict";
importScripts("./notification-worker.js");
const scope = self.registration.scope;
const cacheName = "status-review-v2-" + new URL(scope).pathname;
const shell = ["", "tokens.css","style.css","review.css","controls.js","reading.js","asks.js","review.js","selection_messages.js",
  "notifications.js","status-notifications.js","icon-180.png","icon-512.png"];
const addresses = shell.map(name => new URL(name, scope).href);
self.addEventListener("install", event => {
  event.waitUntil(caches.open(cacheName).then(cache => cache.addAll(addresses)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", event => event.waitUntil(self.clients.claim()));
self.addEventListener("fetch", event => {
  if (event.request.method !== "GET" || !addresses.includes(event.request.url)) return;
  const cache = caches.open(cacheName);
  const update = fetch(event.request).then(async response => {
    if (response.ok) await (await cache).put(event.request,response.clone());
    return response;
  });
  event.waitUntil(update.catch(() => {}));
  event.respondWith(cache.then(async store => (await store.match(event.request)) || update));
});
