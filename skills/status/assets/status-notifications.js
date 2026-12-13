"use strict";
(() => {
  const base = document.documentElement.dataset.base || "";
  const sdk = window.PersonalAppNotifications;
  const hub = document.documentElement.dataset.notificationHub || ( location.protocol === "https:" ? "https://" + location.hostname + ":8447" : "http://127.0.0.1:8768");
  sdk.configure({hub,application:"tailnet:status",serviceWorker:base + "/service-worker.js",categories:["reports","asks"]});
  // The worker and the script it imports are always checked with the service, never taken from the browser's cache.
  navigator.serviceWorker?.register(base + "/service-worker.js", {updateViaCache: "none"}).catch(() => {});
  const control = document.getElementById("status-notification-panel");
  if (control) {
    document.getElementById("notification-settings").addEventListener("click", () => {
      control.showModal();
      sdk.mountControl(control.querySelector(".notification-options"));
    });
    control.querySelector("[data-close]").addEventListener("click", () => control.close());
  }
  async function viewed() {
    // A temporary local preview must not acknowledge the installed user's inbox.
    if (document.hidden || window.top !== window ||
        (!base && location.port !== "8766" && !document.documentElement.dataset.notificationHub)) return;
    try {
      const state = await sdk.getStatus();
      if (state.unread_by_application["tailnet:status"]) await sdk.markRead();
      else await sdk.badge(state);
    } catch { /* The review page also operates when the notification host is offline. */ }
  }
  document.addEventListener("visibilitychange", viewed);
  navigator.serviceWorker?.addEventListener("message", event => {
    if (event.data?.type === "notification-change") viewed();
  });
  viewed();
})();
