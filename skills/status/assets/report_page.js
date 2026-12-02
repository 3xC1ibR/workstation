"use strict";
// Navigation for a report served by the Status service: version history, unified triage, and the operation's asks.
(() => {
  const {make, shortDate, createSnooze, request, measure, localizeTimes} = window.StatusControls;
  const configuration = JSON.parse(document.getElementById("status-configuration").textContent);
  localizeTimes();
  measure({type: "item_open", view: "operation", item_kind: "operation", item: configuration.report});

  const triageBar = document.getElementById("operation-triage");
  let triage = configuration.triage || (configuration.dismissed ? {type: "dismissed"} : null);
  let busy = false, triageError = "";

  function triageLabel(record) {
    if (!record) return "";
    if (record.type === "absorbed") return "Absorbed";
    if (record.type === "later") return "Saved for later";
    if (record.type === "snoozed") return `Snoozed until ${shortDate(record.snooze_until)}`;
    return "Dismissed";
  }

  async function applyTriage(action, extra = {}) {
    if (busy) return;
    busy = true; triageError = ""; renderTriage();
    try {
      const updated = await request("/api/operation-triage", {id: configuration.report, action, ...extra});
      triage = updated.triage || null;
    } catch (error) {
      triageError = error.message;
    } finally {
      busy = false; renderTriage();
    }
  }

  function renderTriage() {
    if (!triageBar || !configuration.latest) return;
    triageBar.hidden = false;
    const nodes = [];
    const add = (label, handler, title) => {
      const button = make("button", label, "quiet");
      button.type = "button"; button.disabled = busy;
      if (title) button.title = title;
      button.onclick = handler;
      nodes.push(button);
    };
    if (triage) {
      const status = make("span", triageLabel(triage), triage.type === "absorbed" ? "outcome-accepted" : "triage-status");
      nodes.push(status);
      if (triage.type === "later" || triage.type === "snoozed") {
        add("Absorb", () => applyTriage("absorb"), "Mark useful work done without negative signal");
      }
      add("Reopen", () => applyTriage("reopen"), "Return this operation to Open");
    } else {
      add("Absorb", () => applyTriage("absorb"), "Mark useful work done without negative signal");
      add("Later", () => applyTriage("later"), "Move to Later reading list");
      nodes.push(createSnooze(until => applyTriage("snooze", {snooze_until: until}), busy));
      add("Dismiss", () => applyTriage("dismiss"), "Hide from Open until next version (negative signal)");
    }
    if (triageError) nodes.push(make("span", triageError, "failure-text"));
    triageBar.replaceChildren(...nodes);
  }
  renderTriage();

  const history = document.querySelector(".version-history");
  document.addEventListener("click", event => { if (history?.open && !history.contains(event.target)) history.open = false; });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && history?.open) { history.open = false; history.querySelector("summary").focus(); } });
  const section = document.getElementById("operation-asks");
  function showAsks(fresh = false) {
    return request("/api/operations/" + configuration.operation + (fresh ? "?fresh=asks" : "")).then(({asks, public_url}) => {
      section.hidden = !asks.available || !asks.asks.length;
      if (section.hidden) return;
      const list = make("ol", null, "rows");
      for (const ask of asks.asks) list.append(window.StatusAsks.createAskRow(ask, {changed: () => showAsks(true), publicUrl: public_url, within: "operation"}));
      const heading = make("h2", "Needs you "); heading.append(make("span", String(asks.asks.length), "count"));
      section.replaceChildren(heading, list);
      window.StatusControls.fitTitles(section);
    }).catch(() => {});
  }
  showAsks();

  // A new version of this operation replaces the open one as soon as it is published, at the same scroll position.
  // While he is part-way through writing (a response, an ask, a message about a selection) it is offered instead.
  const ARRIVED = "status-version-arrived", POLL_MILLISECONDS = 5000;
  const arrived = JSON.parse(sessionStorage.getItem(ARRIVED) || "null");
  if (arrived && arrived.report === configuration.report) {
    sessionStorage.removeItem(ARRIVED);
    requestAnimationFrame(() => scrollTo(0, arrived.scroll));
    const note = make("p", "Updated to the newest version just now. Earlier versions are in the version menu.", "version-arrived");
    note.setAttribute("role", "status");
    document.querySelector("article.sheet")?.prepend(note);
  }
  if (configuration.latest) {
    const writing = () => Boolean(document.querySelector('[data-dirty="true"]') || document.activeElement?.matches?.("textarea, input")
      || document.querySelector(".selection-panel:not([hidden])") || window.StatusAsks?.editing?.());
    const show = latest => {
      sessionStorage.setItem(ARRIVED, JSON.stringify({report: latest, scroll: scrollY}));
      location.replace(`${window.StatusControls.base}/reports/${latest}`);
    };
    let offered = false, checking = false;
    async function check() {
      if (checking || document.visibilityState !== "visible") return;
      checking = true;
      try {
        const {latest} = await request(`/api/operations/${configuration.operation}/latest`);
        if (latest === configuration.report) return;
        if (!writing()) { show(latest); return; }
        if (offered) return;
        offered = true;
        const note = make("p", "A newer version arrived. ", "version-arrived");
        note.setAttribute("role", "status");
        const open = make("button", "Show it", "quiet");
        open.type = "button";
        open.onclick = () => show(latest);
        note.append(open);
        document.querySelector("article.sheet")?.prepend(note);
      } catch { /* the service is restarting or unreachable; the next check tries again */ }
      finally { checking = false; }
    }
    setInterval(check, POLL_MILLISECONDS);
    document.addEventListener("visibilitychange", check);
  }
})();
