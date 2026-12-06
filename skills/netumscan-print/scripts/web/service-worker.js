/* Cache only the editor. Printer readiness and print requests always require the server. */
const name = "bedside-printer-shell-v2";
const files = ["/", "/app.css", "/app.js", "/apple-touch-icon.png", "/manifest.webmanifest"];
self.addEventListener("install", event => event.waitUntil(caches.open(name).then(cache => cache.addAll(files)).then(() => self.skipWaiting())));
self.addEventListener("activate", event => event.waitUntil(
  caches.keys().then(keys => Promise.all(keys.filter(key => key.startsWith("bedside-printer-shell-") && key !== name)
    .map(key => caches.delete(key)))).then(() => self.clients.claim())
));
self.addEventListener("fetch", event => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin || !files.includes(url.pathname)) return;
  const cache = caches.open(name);
  const update = fetch(event.request).then(async response => {
    if (response.ok) await (await cache).put(url.pathname,response.clone());
    return response;
  });
  event.waitUntil(update.catch(() => {}));
  event.respondWith(cache.then(async store => (await store.match(url.pathname)) || update));
});
