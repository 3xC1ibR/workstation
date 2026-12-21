"use strict";
// A report served by the Status service: its response, version history, the operation's asks, and newer versions.
(() => {
  const {make, request, measure, localizeTimes, mountItemResponse} = window.StatusControls;
  const configuration = JSON.parse(document.getElementById("status-configuration").textContent);
  window.StatusReading?.show("report", configuration.report);
  localizeTimes();
  measure({type: "item_open", view: "operation", item_kind: "operation", item: configuration.report});

  // The response is drawn once, with the controls every item shares. A report with a decision draws it beside that
  // decision, whose question and reasoning the page already states; any other report draws it under what needs him.
  // Only the latest version takes a response; an earlier one says so in its version notice.
  let response = null;
  if (configuration.item) {
    const decision = document.querySelector("#operation-decisions li[data-decision-item]");
    const beside = configuration.item.primary_decision ? decision?.querySelector(".operation-decision-controls") : null;
    const section = document.getElementById("item-response");
    const mount = beside || section;
    if (mount) {
      if (mount === section) section.hidden = false;
      response = mountItemResponse(mount, {item: configuration.item, stated: true, drawn: () => {
        // The written list of options gives way to the same options as choices, and returns when they are not offered.
        const written = decision?.querySelector(".decision-options");
        if (written && beside) written.hidden = Boolean(beside.querySelector(".choices"));
      }});
    }
  }

  const history = document.querySelector(".version-history");
  document.addEventListener("click", event => { if (history?.open && !history.contains(event.target)) history.open = false; });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && history?.open) { history.open = false; history.querySelector("summary").focus(); } });
  const section = document.getElementById("operation-asks");
  function showAsks(fresh = false) {
    return request("/api/operations/" + configuration.operation + (fresh ? "?fresh=asks" : "")).then(({asks, public_url}) => {
      const related = [...asks.asks, ...(asks.history || [])];
      section.hidden = !asks.available || !related.length;
      if (section.hidden) return;
      // Open asks are current work: one already named on a decision mounts beside that decision so the question is
      // never asked twice on the same page; remaining open asks stand under Related asks, and closed asks fold below.
      const allOpen = related.filter(ask => !ask.status || ask.status === "open"), closed = related.filter(ask => !allOpen.includes(ask));
      for (const host of document.querySelectorAll("#operation-decisions li[data-ask-id] .operation-decision-controls")) host.replaceChildren();
      const open = [];
      for (const ask of allOpen) {
        const inlineHost = ask.id != null
          ? document.querySelector(`#operation-decisions li[data-ask-id="${CSS.escape(String(ask.id))}"] .operation-decision-controls`)
          : null;
        if (inlineHost) {
          const list = make("ol", null, "rows");
          list.append(window.StatusAsks.createAskRow(ask, {changed: () => showAsks(true), publicUrl: public_url, within: "operation",
                                                           currentPath: "/operations/" + configuration.operation, defaultOpen: true}));
          inlineHost.replaceChildren(list);
          window.StatusControls.fitTitles(inlineHost);
        } else {
          open.push(ask);
        }
      }
      section.hidden = !asks.available || (!open.length && !closed.length);
      if (section.hidden) { section.replaceChildren(); return; }
      const parts = [];
      if (open.length) {
        const heading = make("h2", "Related asks "), list = make("ol", null, "rows");
        heading.append(make("span", String(open.length), "count"));
        for (const ask of open) {
          list.append(window.StatusAsks.createAskRow(ask, {changed: () => showAsks(true), publicUrl: public_url, within: "operation",
                                                     currentPath: "/operations/" + configuration.operation}));
        }
        parts.push(heading, list);
      }
      if (closed.length) {
        const history = make("details", null, "closed-asks"), summary = make("summary", "Closed asks "), list = make("ul", null, "link-list");
        history.open = Boolean(section.querySelector(".closed-asks")?.open);
        summary.append(make("span", String(closed.length), "count"));
        for (const ask of closed) {
          const row = make("li"), link = make(ask.thread_link ? "a" : "span", ask.title);
          if (ask.thread_link) link.href = ask.thread_link;
          row.append(ask.status[0].toUpperCase() + ask.status.slice(1) + " · ", link);
          list.append(row);
        }
        history.append(summary, list);
        parts.push(history);
      }
      section.replaceChildren(...parts);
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
    const writing = () => Boolean(response?.writing() || document.querySelector('[data-dirty="true"]') || document.activeElement?.matches?.("textarea, input")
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
