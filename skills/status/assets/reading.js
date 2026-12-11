"use strict";
// One foreground reading clock per review tab, shared with its full-report sheet.
(() => {
  const {request} = window.StatusControls;
  const sheet = document.documentElement.dataset.sheet === "true" && window.parent !== window
    ? window.parent.StatusReading : null;
  const ENGAGEMENT_MS = 30_000, CHECKPOINT_MS = 10_000, MAX_VIEW_MS = 86_400_000;
  const same = (first, second) => first?.kind === second?.kind && first?.id === second?.id;
  let primary = null, current = null, contact = null;
  let suspended = false, cursor = performance.now(), expires = cursor;
  const pending = new Map();

  const foreground = () => !suspended && document.visibilityState === "visible" && document.hasFocus();
  const identity = node => node ? {kind: node.dataset.readingKind, id: node.dataset.readingId} : null;
  function account(now) {
    if (current) current.active = Math.min(MAX_VIEW_MS, current.active + Math.max(0, Math.min(now, expires) - cursor));
    cursor = now;
  }
  function flush(view) {
    if (!view?.started) return;
    const active = Math.floor(view.active), decision = view.decision;
    if (active === view.saved && decision?.sequence === view.savedDecision) return;
    pending.set(view.key, view);
    void request("/api/reading", {kind: view.kind, id: view.id, view: view.key, active_ms: active,
      ...(decision ? {decision} : {})}, {keepalive: true}).then(() => {
      view.saved = Math.max(view.saved, active);
      if (decision) view.savedDecision = Math.max(view.savedDecision || 0, decision.sequence);
      if (Math.floor(view.active) === view.saved && view.decision?.sequence === view.savedDecision) pending.delete(view.key);
    }).catch(() => {});
  }
  function select(item, engaged = false) {
    const now = performance.now();
    account(now);
    if (!same(current, item)) {
      flush(current);
      current = item && {kind: item.kind, id: item.id, key: crypto.randomUUID(), active: 0, saved: -1, sequence: 0};
      expires = now;
      engaged ||= Boolean(current);
    }
    if (engaged && foreground()) {
      expires = now + ENGAGEMENT_MS;
      if (current && !current.started) {
        current.started = true;
        flush(current);
      }
    }
  }
  function show(kind, id) {
    const next = id ? {kind, id: String(id)} : null;
    if (same(primary, next)) return;
    primary = next;
    contact = null;
    select(primary);
  }
  let lastInput = -Infinity;
  function engage(event, fromSheet = false) {
    if (!event.isTrusted || !foreground()) return;
    const now = performance.now();
    if (event.type === "scroll" && now - lastInput > 1000) return;
    if (event.type !== "scroll") lastInput = now;
    const target = event.target?.closest?.("[data-reading-id]");
    if (target && event.type !== "scroll") contact = target;
    else if (!fromSheet && event.type !== "scroll") contact = null;
    const rect = contact?.getBoundingClientRect();
    if (!contact?.isConnected || !rect?.height || rect.bottom <= 0 || rect.top >= contact.ownerDocument.defaultView.innerHeight) contact = null;
    select(identity(contact) || primary, true);
  }
  function stage(kind, id) {
    if (sheet) return sheet.stage(kind, id);
    const target = {kind, id: String(id)};
    const matches = same(current, target);
    select(target, true);
    const view = current;
    const decision = {sequence: ++view.sequence, active_ms: Math.floor(view.active)};
    flush(view);
    if (!matches && !same(primary, target) && !same(identity(contact), target)) select(primary);
    return () => {
      if (!view.decision || decision.sequence > view.decision.sequence) view.decision = decision;
      flush(view);
    };
  }
  function pause() {
    const now = performance.now();
    account(now);
    expires = now;
    flush(current);
    for (const view of pending.values()) if (view !== current) flush(view);
  }
  function resume() {
    if (!foreground()) return;
    cursor = performance.now();
    expires = cursor;
    select(current, true);
  }
  window.StatusReading = {show: sheet ? () => {} : show, stage, engage};
  for (const event of ["pointerdown", "pointermove", "keydown", "wheel", "touchmove", "scroll"]) {
    addEventListener(event, entry => sheet ? sheet.engage(entry, true) : engage(entry), {capture: true, passive: true});
  }
  if (sheet) {
    addEventListener("focus", entry => sheet.engage(entry, true));
    return;
  }
  addEventListener("blur", pause);
  addEventListener("focus", resume);
  addEventListener("pagehide", () => { suspended = true; pause(); });
  addEventListener("pageshow", () => { suspended = false; resume(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") resume(); else pause();
  });
  setInterval(() => {
    if (foreground()) account(performance.now());
    else if (expires > cursor) pause();
    if (!foreground()) return;
    flush(current);
    for (const view of pending.values()) if (view !== current) flush(view);
  }, CHECKPOINT_MS);
})();
