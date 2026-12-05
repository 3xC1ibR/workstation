/* Shared classic service-worker handlers. The installing application owns its fetch policy. */
(() => {
  async function badge(count) {
    try {
      if (count > 0) await self.navigator.setAppBadge?.(count);
      else await self.navigator.clearAppBadge?.();
    } catch { /* Badging is optional. */ }
  }
  async function refreshClients() {
    for (const client of await self.clients.matchAll({type:"window"})) client.postMessage({type:"notification-change"});
  }
  self.addEventListener("push", event => {
    const item = event.data?.json() || {};
    const hub = item.icon ? new URL(item.icon).origin : self.location.origin;
    const tag = item.tag || String(item.id || "notification");
    event.waitUntil(Promise.all([
      self.registration.showNotification(item.title || "Notification", {body:item.body || "", icon:item.icon,
        tag:item.application + ":" + tag, renotify:!item.silent, silent:!!item.silent,
        data:{id:item.id, url:item.url, application:item.application, scope:item.scope, hub}}),
      badge(item.badge), refreshClients()
    ]));
  });
  self.addEventListener("notificationclick", event => {
    event.notification.close();
    const data = event.notification.data || {};
    const target = new URL(data.url || self.registration.scope, self.registration.scope);
    if (target.protocol !== "https:" && target.origin !== self.location.origin) return;
    async function open() {
      const windows = await self.clients.matchAll({type:"window", includeUncontrolled:true});
      const exact = windows.find(client => client.url === target.href);
      if (exact) return exact.focus();
      const app = windows.find(client => client.url.startsWith(self.registration.scope));
      if (app && target.href.startsWith(self.registration.scope)) {
        try { const page = await app.navigate(target.href); if (page) return page.focus(); } catch {}
      }
      return self.clients.openWindow(target.href);
    }
    async function read() {
      if (!data.id) return;
      const reply = await fetch(new URL("/api/notifications/read", data.hub), {method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({ids:[data.id]})});
      if (reply.ok) {
        const state = await reply.json();
        await badge(data.scope === "*" ? state.unread_total : state.unread_by_application[data.application] || 0);
        await refreshClients();
      }
    }
    event.waitUntil(Promise.allSettled([open(), read()]));
  });
})();
