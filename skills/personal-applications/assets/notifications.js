/* Browser interface to the personal application notification directory. */
(() => {
  "use strict";
  const scriptOrigin = new URL(document.currentScript.src).origin;
  const path = location.pathname.match(/^\/(applications|proxy)\/([^/]+)\//);
  const folder = path ? path[0] : "/";
  const options = {hub: scriptOrigin, application: path ? decodeURIComponent(path[2]) : "*",
    serviceWorker: folder + (path ? "notification-worker.js" : "service-worker.js")};
  let currentDevice;
  function deviceId() {
    if (options.deviceId) return options.deviceId;
    if (!currentDevice) {
      const cookie = document.cookie.match(/(?:^|; )personal_notification_device=([\w-]+)/);
      currentDevice = cookie?.[1] || localStorage.getItem("personal_notification_device") || crypto.randomUUID();
      localStorage.setItem("personal_notification_device", currentDevice);
      document.cookie = "personal_notification_device=" + currentDevice + "; Path=/; Max-Age=31536000; SameSite=Strict" +
        (location.protocol === "https:" ? "; Secure" : "");
    }
    return currentDevice;
  }
  function configure(settings = {}) {
    Object.assign(options, settings);
    return api;
  }
  async function request(path, method = "GET", payload) {
    const response = await fetch(new URL(path, options.hub), {method, cache: "no-store", credentials: "omit",
      ...(payload ? {headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)} : {})});
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Notifications unavailable.");
    return result;
  }
  const appPath = (id) => "/api/applications/" + encodeURIComponent(id);
  const getStatus = () => request("/api/notifications/status?" + new URLSearchParams({
    application: options.application, device_id: deviceId()
  }));
  const send = (data, application = options.application) => request(appPath(application) + "/notifications", "POST", data);
  const sendTest = () => send({title: "Test notification", body: "Push is enabled on this device.",
    url: location.href, target_device: deviceId()}, options.application === "*" ? "launcher" : options.application);
  const setSettings = (settings, application = options.application) =>
    request(appPath(application) + "/notification-settings", "PUT", settings);
  async function markRead(ids) {
    const result = await request("/api/notifications/read", "POST", {
      ...(options.application === "*" ? {} : {application: options.application}), ...(ids ? {ids} : {})});
    await badge(result);
    return result;
  }
  async function badge(state) {
    const count = options.application === "*" ? state.unread_total : state.unread_by_application[options.application] || 0;
    try {
      if (count) await navigator.setAppBadge?.(count);
      else await navigator.clearAppBadge?.();
    } catch { /* Badge permission can differ from notification permission. */ }
  }
  const ios = () => /iPhone|iPad|iPod/i.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const needsInstallation = () => ios() && !navigator.standalone && !matchMedia("(display-mode: standalone)").matches;
  const supported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  async function registration() {
    const worker = await navigator.serviceWorker.register(options.serviceWorker, options.scope ? {scope:options.scope} : {});
    if (worker.active) return worker;
    const installing = worker.installing || worker.waiting;
    if (!installing) throw new Error("Reload the application to finish installation.");
    await new Promise((resolve, reject) => {
      function check() {
        if (installing.state === "activated" || installing.state === "redundant") {
          installing.removeEventListener("statechange", check);
          if (installing.state === "activated") resolve();
          else reject(new Error("The application worker could not start."));
        }
      }
      installing.addEventListener("statechange", check);
      check();
    });
    return worker;
  }
  async function subscribe() {
    if (needsInstallation()) throw new Error("Add to Home Screen for iOS Push");
    if (!supported()) throw new Error("Push is unavailable in this browser.");
    const permission = await Notification.requestPermission();
    if (permission !== "granted") throw new Error("Allow notifications in your device settings.");
    const [worker, keys] = await Promise.all([registration(), request("/api/notifications/vapid-public-key")]);
    const encoded = keys.public_key.replace(/-/g, "+").replace(/_/g, "/");
    const applicationServerKey = Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
    const sub = await worker.pushManager.getSubscription() ||
      await worker.pushManager.subscribe({userVisibleOnly:true, applicationServerKey});
    return request("/api/notifications/subscriptions", "POST", {subscription:sub.toJSON(),
      scope_application:options.application, device_id:deviceId(), label:document.title.slice(0,80) || "Device"});
  }
  async function unsubscribe() {
    const sub = await (await registration()).pushManager.getSubscription();
    if (sub) {
      await request("/api/notifications/subscriptions", "DELETE", {endpoint:sub.endpoint});
      await sub.unsubscribe();
    }
  }
  function button(label, action) {
    const node = document.createElement("button");
    node.type = "button";
    node.textContent = label;
    node.addEventListener("click", action);
    return node;
  }
  function installationSheet() {
    const dialog = document.createElement("dialog");
    dialog.className = "notification-installation";
    const title = document.createElement("h3");
    title.textContent = "Add to Home Screen for iOS Push";
    const instructions = document.createElement("p");
    instructions.textContent = "In Safari, tap Share, then Add to Home Screen. Open the app from its icon to enable notifications.";
    dialog.append(title, instructions, button("Close", () => dialog.close()));
    dialog.setAttribute("aria-label", title.textContent);
    dialog.addEventListener("close", () => dialog.remove(), {once:true});
    document.body.append(dialog);
    dialog.showModal();
  }
  async function mountControl(element, settings = {}) {
    configure(settings);
    async function render() {
      const state = await getStatus();
      await badge(state);
      const feedback = document.createElement("span");
      feedback.setAttribute("role","status");
      function action(label, perform) {
        const node = button(label, async () => {
          node.disabled = true;
          try {
            await perform();
            await render();
            if (perform === sendTest) element.querySelector('[role="status"]').textContent = "Test queued.";
          } catch (error) { feedback.textContent = error.message; }
          finally { node.disabled = false; }
        });
        return node;
      }
      const enable = needsInstallation() ? button("Add to Home Screen for iOS Push", installationSheet) :
        action(state.subscribed ? "Disable on this device" : "Enable on this device", state.subscribed ? unsubscribe : subscribe);
      if (!needsInstallation() && !supported()) {
        enable.disabled = true;
        enable.textContent = "Push unavailable in this browser";
      }
      const test = action("Test push", sendTest);
      test.disabled = !state.subscribed;
      element.replaceChildren(enable, test);
      if (options.application !== "*") {
        element.append(action(state.muted ? "Unmute notifications" : "Mute notifications", () => setSettings({muted:!state.muted})));
      }
      if (options.categories) {
        for (const category of options.categories) {
          const label = document.createElement("label");
          const input = document.createElement("input");
          input.type = "checkbox";
          input.checked = state[category];
          input.onchange = async () => {
            try { await setSettings({[category]:input.checked}); }
            catch (error) { input.checked = !input.checked; feedback.textContent = error.message; }
          };
          label.append(input, category[0].toUpperCase() + category.slice(1));
          element.append(label);
        }
      }
      element.append(feedback);
    }
    try { await render(); } catch (error) {
      element.replaceChildren(button("Retry notifications", () => mountControl(element, settings)));
    }
  }
  const api = {configure,getStatus,subscribe,unsubscribe,send,sendTest,markRead,mountControl,setSettings,badge};
  window.PersonalAppNotifications = api;
})();
