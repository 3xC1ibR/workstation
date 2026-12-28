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
  /* Diagnostics only. Every failure here is discarded so a tap opens as it would without them. */
  async function recordTap(hub, tap, work) {
    try {
      const attempt = crypto.randomUUID();
      const send = async () => {
        try {
          await fetch(new URL("/api/notifications/taps", hub), {method:"POST", keepalive:true,
            headers:{"Content-Type":"application/json"}, body:JSON.stringify({attempt, ...tap}),
            signal:AbortSignal.timeout(5000)});
        } catch { /* The log is unavailable. */ }
      };
      // The first copy survives if the system stops this worker before the outcome is known.
      const started = send();
      if (work) {
        await Promise.race([work, new Promise(resolve => setTimeout(resolve, 10000))]);
        await send();
      }
      await started;
    } catch { /* Recording is optional. */ }
  }
  const errorName = error => String(error?.name || "Error").slice(0, 80);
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
    const tap = {notification:data.id ?? null, application:data.application ?? null,
      path:target.pathname.slice(0, 1024), method:"none", open:"pending", open_error:null,
      navigate_error:null, read:"pending", read_error:null};
    if (target.protocol !== "https:" && target.origin !== self.location.origin) {
      tap.open = "blocked";
      tap.read = "skipped";
      event.waitUntil(recordTap(data.hub, tap));
      return;
    }
    async function open() {
      const windows = await self.clients.matchAll({type:"window", includeUncontrolled:true});
      const exact = windows.find(client => client.url === target.href);
      if (exact) {
        tap.method = "focus";
        return exact.focus();
      }
      const app = windows.find(client => client.url.startsWith(self.registration.scope));
      if (app && target.href.startsWith(self.registration.scope)) {
        tap.method = "navigate";
        try {
          const page = await app.navigate(target.href);
          if (page) return page.focus();
          tap.navigate_error = "NoWindow";
        } catch (error) { tap.navigate_error = errorName(error); }
      }
      tap.method = "openWindow";
      return self.clients.openWindow(target.href);
    }
    async function read() {
      if (!data.id) {
        tap.read = "skipped";
        return;
      }
      const reply = await fetch(new URL("/api/notifications/read", data.hub), {method:"POST",
        headers:{"Content-Type":"application/json"}, body:JSON.stringify({ids:[data.id]})});
      tap.read = reply.ok ? "ok" : "failed";
      if (!reply.ok) tap.read_error = "HTTP " + reply.status;
      if (reply.ok) {
        const state = await reply.json();
        await badge(data.scope === "*" ? state.unread_total : state.unread_by_application[data.application] || 0);
        await refreshClients();
      }
    }
    const work = Promise.allSettled([
      open().then(page => { tap.open = page ? "ok" : "unconfirmed"; },
        error => { tap.open = "failed"; tap.open_error = errorName(error); }),
      read().catch(error => {
        // A badge error after an accepted receipt is not a failed receipt.
        if (tap.read === "pending") { tap.read = "failed"; tap.read_error = errorName(error); }
      })
    ]);
    event.waitUntil(Promise.all([work, recordTap(data.hub, tap, work)]));
  });
})();
