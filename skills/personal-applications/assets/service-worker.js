"use strict";
importScripts("/sdk/notification-worker.js");
const cacheName = "application-directory-v5";
const shell = ["/", "/open/", "/tokens.css", "/directory.css", "/directory.js", "/sdk/notifications.js", "/favicon.svg"];
self.addEventListener("install", event => {
  event.waitUntil((async () => {
    const cache = await caches.open(cacheName);
    await Promise.all([cache.addAll(shell), cache.add("/api/catalog").catch(() => {})]);
    await self.skipWaiting();
  })());
});
self.addEventListener("activate", event => event.waitUntil((async () => {
  const names = await caches.keys();
  await Promise.all(names.filter(name => name.startsWith("application-directory-") && name !== cacheName).map(name => caches.delete(name)));
  await self.clients.claim();
})()));
self.addEventListener("fetch", event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin) return;
  const catalog = url.pathname === "/api/catalog";
  if (!catalog && !shell.includes(url.pathname) && !url.pathname.startsWith("/api/icons/")) return;
  const key = catalog ? "/api/catalog" : request;
  const cache = caches.open(cacheName);
  const update = fetch(request).then(async response => {
    if (response.ok) await (await cache).put(key, response.clone());
    return response;
  });
  event.waitUntil(update.catch(() => {}));
  event.respondWith((async () => {
    const cached = await (await cache).match(key);
    if (!url.searchParams.has("fresh") && cached) return cached;
    return update.catch(() => cached || Response.error());
  })());
});
