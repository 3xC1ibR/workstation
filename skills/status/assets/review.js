"use strict";
(() => {
  const {make, time, elapsed, shortDate, listTitle, fitTitles, createSnooze, base, request, measure,
         WORK_TYPES, DOMAINS, TRIAGE_WORDS} = window.StatusControls;
  const element = id => document.getElementById(id);
  let review = null, signature = "", undo = null, noticeTimer = null, revision = 0, searched = "";
  const WEEK = 7 * 86400e3;
  const olderOpen = {"staff-work": false, explore: false};
  let quietStandingOpen = false, snoozedOpen = false;
  const pending = new Set();
  const filters = {domain: null, workType: null, maxMinutes: null};
  const view = () => document.querySelector('input[name="view"]:checked').value;
  const plural = (count, noun, many = noun + "s") => `${count} ${count === 1 ? noun : many}`;
  const matches = (query, ...parts) => !query || parts.filter(Boolean).join(" ").toLowerCase().includes(query);
  const STATE_WORDS = {on_track: "On track", at_risk: "At risk", off_track: "Off track", blocked: "Blocked", paused: "Paused", done: "Done"};

  function syncUrl() {
    const params = new URLSearchParams();
    if (view() !== "open") params.set("view", view());
    if (filters.domain) params.set("domain", filters.domain);
    if (filters.workType) params.set("work_type", filters.workType);
    if (filters.maxMinutes) params.set("max_minutes", String(filters.maxMinutes));
    const qs = params.toString();
    history.replaceState(null, "", qs ? `${location.pathname}?${qs}` : location.pathname);
  }

  function notice(text, reverse) {
    undo = reverse || null;
    element("review-notice").firstElementChild.textContent = text;
    element("review-undo").hidden = !undo;
    element("review-notice").hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { element("review-notice").hidden = true; undo = null; }, 8000);
  }
  function failure(text) { element("review-error").textContent = text; element("review-error").hidden = !text; }

  const stamp = value => { const node = make("time", elapsed(value)); node.dateTime = value; node.title = time(value); return node; };
  const flag = (text, className) => make("span", text, className);
  function excerpt(text, lead) {
    if (!text) return null;
    const node = make("span", null, "row-excerpt" + (lead ? " row-recommendation" : ""));
    if (lead) node.append(make("strong", lead + " "));
    node.append(text);
    return node;
  }

  function itemBucket(item) {
    if (item.kind === "delivery") {
      const r = item.response;
      if (!r) return "open";
      if (r.type === "snoozed") return "snoozed";
      if (r.type === "later") return "later";
      return item.unread ? "open" : "done";
    }
    const t = item.triage;
    if (!t) return "open";
    if (t.type === "snoozed") return "snoozed";
    if (t.type === "later") return "later";
    return "done";
  }

  function priorityScore(item, now = Date.now()) {
    let score = 0;
    if (item.deadline) {
      const hours = (Date.parse(item.deadline) - now) / 3600e3;
      if (!Number.isNaN(hours)) {
        if (hours <= 24) score += 50;
        else if (hours <= 72) score += 35;
        else if (hours <= 168) score += 20;
      }
    }
    if (item.impact === "high") score += 30;
    else if (item.impact === "medium") score += 15;
    if (item.kind === "operation") {
      if (item.state === "blocked" || item.state === "off_track") score += 25;
      else if (item.state === "at_risk") score += 15;
      if ((item.ask_count || 0) > 0) score += 20;
      if ((item.decision_count || 0) > 0 || (item.needs_you_count || 0) > 0) score += 10;
    } else {
      if (item.reversibility === "irreversible") score += 15;
      else if (item.reversibility === "costly") score += 8;
      if (item.decision || item.recommended_default) score += 10;
    }
    if (item.unread) score += 5;
    return score;
  }

  function deadlineFlag(deadline) {
    if (!deadline) return null;
    const ms = Date.parse(deadline);
    if (Number.isNaN(ms)) return null;
    const hours = (ms - Date.now()) / 3600e3;
    if (hours < 0) return flag("Overdue", "flag-blocking");
    if (hours <= 168) return flag("Due " + shortDate(deadline), "flag-attention");
    return null;
  }

  function triageOutcomeFlag(item) {
    const t = item.kind === "delivery" ? item.response : item.triage;
    if (!t) return null;
    const given = item.kind === "delivery" && t.version !== item.id
      ? ` version ${item.response_version_number || "earlier"}` : "";
    if (t.type === "accepted") return flag("Accepted" + given, "outcome-accepted");
    if (t.type === "absorbed") return flag("Absorbed" + given, "outcome-accepted");
    if (t.type === "later") return flag("Later", "flag-state");
    if (t.type === "snoozed") return flag("Snoozed until " + shortDate(t.snooze_until), "flag-state");
    if (t.type === "dismissed") return flag("Dismissed" + given, "outcome-dismissed");
    return null;
  }

  // A row is a title and one quiet line: outcome/urgency, domain, time budget, then recommendation or summary.
  function row({key, kind, state, closed, href, title, flags, excerptNode, at, actionNodes}) {
    const item = make("li", null, "row");
    item.dataset.key = key; item.dataset.state = state; item.dataset.closed = String(Boolean(closed));
    item.dataset.kind = kind;
    const main = make("div", null, "row-main"), link = make("a", listTitle(title), "row-title");
    link.href = href;
    if (state === "unread") link.setAttribute("aria-label", "Unread: " + title);
    main.append(link);
    const parts = flags.filter(Boolean);
    if (excerptNode) parts.push(excerptNode);
    if (parts.length) {
      const details = make("p", null, "row-meta");
      parts.forEach((part, index) => { if (index) details.append(" · "); details.append(part); });
      main.append(details);
    }
    const marker = make("span", null, "marker"); marker.setAttribute("aria-hidden", "true");
    const aside = make("div", null, "row-aside"); aside.append(stamp(at));
    const controls = make("div", null, "row-actions");
    for (const node of actionNodes || []) controls.append(node);
    item.append(marker, main, aside, controls);
    return item;
  }

  function makeActionButton(label, handler, className, disabled) {
    const button = make("button", label, className || "");
    button.type = "button";
    button.disabled = disabled;
    button.onclick = event => { event.stopPropagation(); handler(); };
    return button;
  }

  function buildActions(item, bucket) {
    const key = `${item.kind}-${item.kind === "delivery" ? item.series : item.id}`;
    const disabled = pending.has(key);
    const nodes = [];
    const act = (action, extra) => item.kind === "delivery" ? respond(item, action, extra) : triageOperation(item, action, extra);
    if (bucket === "open") {
      if (item.kind === "delivery" && !item.response && item.recommended_default
          && item.reversibility !== "irreversible" && item.work_type === "staff_work") {
        nodes.push(makeActionButton("Do it", () => act("accept", {choice: "recommended_default"}), "", disabled));
      }
      nodes.push(makeActionButton("Absorb", () => act("absorb"), "quiet", disabled));
      nodes.push(makeActionButton("Later", () => act("later"), "quiet", disabled));
      nodes.push(createSnooze(until => act("snooze", {snooze_until: until}), disabled));
      nodes.push(makeActionButton("Dismiss", () => act("dismiss"), "quiet", disabled));
    } else if (bucket === "later" || bucket === "snoozed") {
      nodes.push(makeActionButton("Absorb", () => act("absorb"), "quiet", disabled));
      nodes.push(makeActionButton("Reopen", () => act("reopen"), "quiet", disabled));
      nodes.push(makeActionButton("Dismiss", () => act("dismiss"), "quiet", disabled));
    } else {
      nodes.push(makeActionButton("Reopen", () => act("reopen"), "quiet", disabled));
    }
    return nodes;
  }

  function unifiedRow(item, {showType = false} = {}) {
    const bucket = itemBucket(item);
    const closed = bucket === "done";
    const key = `${item.kind}-${item.kind === "delivery" ? item.series : item.id}`;
    const outcome = triageOutcomeFlag(item);
    const domainWord = DOMAINS[item.domain] ? flag(DOMAINS[item.domain], "row-domain") : null;
    const typeWord = showType && WORK_TYPES[item.work_type] ? flag(WORK_TYPES[item.work_type], "row-work-type") : null;
    const timeWord = item.total_minutes ? flag(`~${item.total_minutes}m`, "row-time") : null;
    const isUnread = item.unread && bucket === "open";
    const flags = [];
    if (outcome) flags.push(outcome);
    if (bucket === "open") {
      const due = deadlineFlag(item.deadline);
      if (due) flags.push(due);
      if (item.kind === "delivery") {
        if (item.reversibility === "irreversible") flags.push(flag("Irreversible", "flag-blocking"));
        else if (item.reversibility === "costly") flags.push(flag("Costly to reverse", "flag-attention"));
        if (!due && item.impact === "high") flags.push(flag("High impact", "flag-attention"));
      } else {
        if (item.ask_count) flags.push(flag(plural(item.ask_count, "ask") + " open", "flag-needs"));
        if (item.decision_count) flags.push(flag(plural(item.decision_count, "decision"), "flag-needs"));
        if (item.needs_you_count) flags.push(flag(item.needs_you_count + " for you to do", "flag-needs"));
        if (item.response_field_count) flags.push(flag(plural(item.response_field_count, "question") + " for you", "flag-needs"));
        if (!due && item.impact === "high" && !item.ask_count && !["blocked", "off_track"].includes(item.state)) {
          flags.push(flag("High impact", "flag-attention"));
        }
      }
    }
    if (typeWord) flags.push(typeWord);
    if (domainWord) flags.push(domainWord);
    if (timeWord) flags.push(timeWord);
    if (item.kind === "delivery" && !outcome && item.version_count > 1) flags.push(`v${item.version_count}`);

    const href = item.kind === "delivery" ? `${base}/deliveries/${item.id}` : `${base}/reports/${item.latest}`;
    const excerptNode = item.kind === "delivery" && !item.response && item.recommended_default
      ? excerpt(item.recommended_default, "Recommended:") : excerpt(item.summary);
    const node = row({
      key, kind: item.kind, state: isUnread ? "unread" : "read", closed, href, title: item.title,
      flags, excerptNode, at: item.received_at, actionNodes: buildActions(item, bucket)
    });
    if (item.kind === "operation") {
      if (review.operations.filter(other => other.title === item.title).length > 1 && item.subject) {
        const meta = node.querySelector(".row-meta");
        meta?.prepend(make("span", item.subject, "row-subject"), " · ");
      }
      node.dataset.operationState = item.state || "unknown";
      const link = node.querySelector(".row-title"), stateWord = STATE_WORDS[item.state] || "State not reported";
      link.setAttribute("aria-label", `${isUnread ? "Unread: " : ""}${item.title} · ${stateWord}`);
      link.title = `${item.title} · ${stateWord}`;
    }
    return node;
  }

  // Ribbon Field accepted a resolution: drop the ask at once, then read Ribbon Field's list again.
  function askChanged(message, id) {
    review.asks.asks = review.asks.asks.filter(ask => ask.id !== id);
    signature = ""; render(); notice(message); load(true);
  }
  const askRow = ask => window.StatusAsks.createAskRow(ask, {changed: askChanged, publicUrl: review.public_url});

  function fill(list, items, build) {
    const focused = document.activeElement?.closest?.(".row"), focusKey = list.contains(focused) && focused.dataset.key;
    const focusIndex = focusKey ? [...focused.querySelectorAll("a, button, textarea, summary")].indexOf(document.activeElement) : -1;
    list.replaceChildren(...items.map(build));
    if (focusKey) [...(list.querySelector(`[data-key="${focusKey}"]`)?.querySelectorAll("a, button, textarea, summary") || [])][focusIndex]?.focus({preventScroll: true});
  }

  function renderStanding(items, query, show) {
    const node = element("standing"), container = node.querySelector(".operation-groups");
    const focused = document.activeElement?.closest?.(".row"), focusKey = container.contains(focused) && focused.dataset.key;
    const focusIndex = focusKey ? [...focused.querySelectorAll("a, button, summary")].indexOf(document.activeElement) : -1;
    const summaryFocused = document.activeElement === container.querySelector(".operation-disclosure > summary");
    const collapseQuiet = show === "open" || show === "all";
    const quiet = make("details", null, "operation-disclosure");
    const quietCount = items.filter(item => ["on_track", "paused", "done"].includes(item.state)).length;
    quiet.append(make("summary", `On track and done · ${quietCount}`));
    quiet.open = Boolean(query) || quietStandingOpen;
    quiet.ontoggle = () => { if (quiet.isConnected && !query) quietStandingOpen = quiet.open; };
    const groups = [];
    for (const state of ["blocked", "off_track", "at_risk", "unknown", "on_track", "paused", "done"]) {
      const entries = items.filter(item => (STATE_WORDS[item.state] ? item.state : "unknown") === state)
        .sort((a, b) => (priorityScore(b) - priorityScore(a)) || (Date.parse(b.received_at) - Date.parse(a.received_at)));
      if (!entries.length) continue;
      const group = make("div", null, "operation-group"), heading = make("h3", STATE_WORDS[state] || "State not reported", "operation-subhead");
      heading.dataset.state = state;
      heading.append(make("span", String(entries.length), "count"));
      const list = make("ol", null, "rows"); fill(list, entries, item => unifiedRow(item)); group.append(heading, list);
      if (collapseQuiet && ["on_track", "paused", "done"].includes(state)) quiet.append(group); else groups.push(group);
    }
    if (collapseQuiet && quietCount) groups.push(quiet);
    container.replaceChildren(...groups);
    if (focusKey) [...(container.querySelector(`[data-key="${focusKey}"]`)?.querySelectorAll("a, button, summary") || [])][focusIndex]?.focus({preventScroll: true});
    else if (summaryFocused) quiet.querySelector("summary").focus({preventScroll: true});
    node.querySelector(".count").textContent = String(items.length);
    node.hidden = !items.length;
    return items.length;
  }

  function renderPrioritySection(name, items, build, query) {
    const node = element(name), group = node.querySelector(".older");
    const at = item => Date.parse(item.received_at) || 0;
    const sorted = [...items].sort((a, b) => (priorityScore(b) - priorityScore(a)) || (at(b) - at(a)));
    let older = group ? sorted.filter(item => Date.now() - at(item) > WEEK && priorityScore(item) < 35) : [];
    if (older.length === sorted.length) older = [];
    fill(node.querySelector(".rows"), sorted.filter(item => !older.includes(item)), build);
    node.querySelector(".count").textContent = String(sorted.length);
    node.hidden = !sorted.length;
    if (group) {
      fill(group.querySelector(".rows"), older, build);
      group.querySelector(".count").textContent = String(older.length);
      group.hidden = !older.length;
      if (query !== searched) group.open = query ? true : olderOpen[name];
    }
    return sorted.length;
  }

  function renderSnoozed(items, query) {
    const node = element("snoozed"), details = node.querySelector(".snoozed-disclosure");
    const sorted = [...items].sort((a, b) => {
      const ta = (a.kind === "delivery" ? a.response?.snooze_until : a.triage?.snooze_until) || "";
      const tb = (b.kind === "delivery" ? b.response?.snooze_until : b.triage?.snooze_until) || "";
      return (Date.parse(ta) || 0) - (Date.parse(tb) || 0);
    });
    fill(details.querySelector(".rows"), sorted, item => unifiedRow(item, {showType: true}));
    details.querySelector(".count").textContent = String(sorted.length);
    if (query !== searched) details.open = query ? true : snoozedOpen;
    node.hidden = !sorted.length;
    return sorted.length;
  }

  function renderFilters() {
    const bar = element("review-filters");
    const makeGroup = (label, entries, active, onSelect) => {
      const group = make("div", null, "filter-group");
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", label);
      for (const [value, text] of entries) {
        const button = make("button", text, "filter-pill");
        button.type = "button";
        const selected = active === value;
        button.setAttribute("aria-pressed", String(selected));
        button.onclick = () => { onSelect(selected ? null : value); syncUrl(); render(); };
        group.append(button);
      }
      return group;
    };
    const domainGroup = makeGroup("Domain", Object.entries(DOMAINS), filters.domain, value => { filters.domain = value; });
    const typeGroup = makeGroup("Work type", Object.entries(WORK_TYPES), filters.workType, value => { filters.workType = value; });
    const timeGroup = makeGroup("Time available", [[5, "≤ 5m"], [15, "≤ 15m"]], filters.maxMinutes, value => { filters.maxMinutes = value; });
    const children = [domainGroup, typeGroup, timeGroup];
    if (filters.domain || filters.workType || filters.maxMinutes) {
      const clear = make("button", "Clear", "quiet filter-clear");
      clear.type = "button";
      clear.onclick = () => { filters.domain = filters.workType = filters.maxMinutes = null; syncUrl(); render(); };
      children.push(clear);
    }
    bar.replaceChildren(...children);
  }

  function itemMatchesFilters(item, query) {
    if (filters.domain && item.domain !== filters.domain) return false;
    if (filters.workType && item.work_type !== filters.workType) return false;
    if (filters.maxMinutes && (item.total_minutes || 1) > filters.maxMinutes) return false;
    if (!query) return true;
    return matches(query, item.title, item.subject, item.summary, item.recommended_default, item.category,
      DOMAINS[item.domain], WORK_TYPES[item.work_type], item.origin?.agent, item.origin?.workspace);
  }

  function render() {
    renderFilters();
    if (!review) return;
    const show = view(), query = element("review-search").value.trim().toLowerCase();
    const allItems = [
      ...review.deliveries.map(d => ({...d, kind: "delivery"})),
      ...review.operations.map(o => ({...o, kind: "operation"})),
    ];
    const inView = item => {
      const bucket = itemBucket(item);
      if (show === "all") return true;
      if (show === "open") return bucket === "open";
      if (show === "later") return bucket === "later";
      return bucket === "done";
    };
    const hideAsks = show === "done" || show === "later" || Boolean(filters.workType) || Boolean(filters.domain);
    const asks = hideAsks ? [] : review.asks.asks.filter(ask => matches(query, ask.title, ask.detail, ask.context, ask.unblocks, ask.project_label, ask.thread_title));
    const visible = allItems.filter(item => inView(item) && itemMatchesFilters(item, query));
    const snoozedItems = show === "open" ? allItems.filter(item => itemBucket(item) === "snoozed" && itemMatchesFilters(item, query)) : [];

    const staffWork = visible.filter(item => item.work_type === "staff_work");
    const explore = visible.filter(item => item.work_type === "prototype" || item.work_type === "exploratory");
    const standing = visible.filter(item => item.work_type === "standing");

    // Render asks without priority resort (keeps Ribbon Field order).
    const asksNode = element("asks");
    fill(asksNode.querySelector(".rows"), asks, askRow);
    asksNode.querySelector(".count").textContent = String(asks.length);
    asksNode.hidden = !asks.length;

    const shown = asks.length
      + renderPrioritySection("staff-work", staffWork, item => unifiedRow(item), query)
      + renderPrioritySection("explore", explore, item => unifiedRow(item, {showType: true}), query)
      + renderSnoozed(snoozedItems, query)
      + renderStanding(standing, query, show);

    for (const [name, count] of [["asks", asks.length], ["staff-work", staffWork.length], ["explore", explore.length], ["standing", standing.length]]) {
      const badge = document.querySelector(`.section-index a[href="#${name}"] .count`);
      if (badge) badge.textContent = String(count);
    }
    searched = query;
    fitTitles();

    element("review-source").hidden = review.asks.available || show === "done" || show === "later";
    element("review-source").replaceChildren(...(review.asks.available ? [] : [make("strong", "Asks unavailable. "), review.asks.reason]));

    const openItems = allItems.filter(item => itemBucket(item) === "open");
    const openDecisions = openItems.filter(item => item.work_type === "staff_work").length;
    const openExplore = openItems.filter(item => item.work_type === "prototype" || item.work_type === "exploratory").length;
    const openStandingAlert = openItems.filter(item => item.work_type === "standing" && ["blocked", "off_track", "at_risk"].includes(item.state)).length;
    const blocking = review.asks.asks.filter(ask => ask.blocking).length;
    element("review-counts").textContent = [
      review.asks.asks.length ? plural(review.asks.asks.length, "ask") + (blocking ? ` (${blocking} blocking)` : "") : null,
      openDecisions ? plural(openDecisions, "decision") + " ready" : null,
      openExplore ? plural(openExplore, "prototype or read", "prototypes & reads") : null,
      openStandingAlert ? plural(openStandingAlert, "standing alert") : null,
    ].filter(Boolean).join(" · ") || (review.asks.available ? "Nothing is waiting for you" : "");

    const empty = element("review-empty");
    empty.hidden = shown > 0;
    if (!shown) {
      const hasFilters = Boolean(query || filters.domain || filters.workType || filters.maxMinutes);
      const nothing = !allItems.length;
      empty.firstElementChild.textContent = hasFilters ? "No matches"
        : show === "later" ? "Reading list is empty"
        : show === "done" ? "No completed items yet"
        : nothing ? "No reports or deliveries yet" : "All reviewed";
      empty.lastElementChild.textContent = hasFilters ? "Clear active filters or search terms to see more items."
        : show === "later" ? "Use Later on prototypes or deep reads to keep them here out of your immediate queue."
        : show === "done" ? "Items you accept, absorb, or dismiss are kept here."
        : "";
    }
    updateSection();
    const badgeCount = openDecisions + review.asks.asks.length + openStandingAlert;
    document.title = (badgeCount ? `(${badgeCount}) ` : "") + "Review";
  }

  async function load(freshAsks = false) {
    const current = ++revision;
    try {
      const result = await request("/api/review" + (freshAsks ? "?fresh=asks" : ""));
      if (current !== revision) return;
      failure("");
      element("review-coverage").hidden = !result.unreadable;
      element("review-coverage").textContent = `${plural(result.unreadable, "record")} could not be read. Everything else remains available.`;
      const next = JSON.stringify(result);
      if (next !== signature) { signature = next; review = result; render(); }
    } catch (error) { if (current === revision) failure(error.message); }
  }

  async function change(key, action, message, reverse) {
    if (pending.has(key)) return;
    pending.add(key); revision += 1; render();
    try { await action(); failure(""); if (message) notice(message, reverse); }
    catch (error) { failure(error.message); }
    finally { pending.delete(key); signature = ""; await load(); }
  }
  function respond(delivery, action, extra = {}) {
    const message = {
      accept: "Accepted.",
      absorb: "Marked absorbed.",
      later: "Moved to Later.",
      snooze: extra.snooze_until ? `Snoozed until ${shortDate(extra.snooze_until)}.` : "Snoozed.",
      dismiss: "Dismissed.",
      reopen: "",
    }[action];
    return change("delivery-" + delivery.series, () => request("/api/delivery-response", {id: delivery.id, action, ...extra}),
      message, action === "reopen" ? null : () => respond(delivery, "reopen"));
  }
  function triageOperation(operation, action, extra = {}) {
    const message = {
      absorb: "Marked absorbed.",
      later: "Moved to Later.",
      snooze: extra.snooze_until ? `Snoozed until ${shortDate(extra.snooze_until)}.` : "Snoozed.",
      dismiss: "Dismissed until its next version.",
      reopen: "",
    }[action];
    return change("operation-" + operation.id, () => request("/api/operation-triage", {id: operation.latest, action, ...extra}),
      message, action === "reopen" ? null : () => triageOperation(operation, "reopen"));
  }

  document.querySelector("form").onsubmit = event => event.preventDefault();
  const parameters = new URLSearchParams(location.search);
  if (["later", "done", "all"].includes(parameters.get("view"))) {
    document.querySelector(`input[name="view"][value="${parameters.get("view")}"]`).checked = true;
  }
  if (parameters.get("domain") && DOMAINS[parameters.get("domain")]) filters.domain = parameters.get("domain");
  if (parameters.get("work_type") && WORK_TYPES[parameters.get("work_type")]) filters.workType = parameters.get("work_type");
  if ([5, 15].includes(Number(parameters.get("max_minutes")))) filters.maxMinutes = Number(parameters.get("max_minutes"));

  for (const input of document.querySelectorAll('input[name="view"]')) input.addEventListener("change", () => {
    syncUrl(); render();
  });
  element("review-search").addEventListener("input", render);
  element("review-search").addEventListener("focus", event => { event.target.closest(".search").dataset.expanded = ""; });
  element("review-search").addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    event.preventDefault(); event.target.value = ""; event.target.blur();
    delete event.target.closest(".search").dataset.expanded; render();
  });
  for (const name of Object.keys(olderOpen)) {
    const group = element(name).querySelector(".older");
    group.addEventListener("toggle", () => { if (!element("review-search").value.trim()) olderOpen[name] = group.open; });
  }
  element("snoozed").querySelector(".snoozed-disclosure").addEventListener("toggle", event => {
    if (!element("review-search").value.trim()) snoozedOpen = event.target.open;
  });
  element("review-undo").onclick = () => { const reverse = undo; element("review-notice").hidden = true; undo = null; if (reverse) reverse(); };
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !window.StatusAsks.editing()) load(); });
  const timer = setInterval(() => { if (!document.hidden && !pending.size && !window.StatusAsks.editing() && !document.querySelector(".triage-snooze[open]")) load(); }, 20000);
  addEventListener("pagehide", () => clearInterval(timer));
  addEventListener("pageshow", event => { if (event.persisted) load(); });
  const updateSection = () => {
    const links = [...document.querySelectorAll(".section-index a")];
    const visible = links.filter(link => !element(link.hash.slice(1)).hidden);
    const boundary = document.querySelector(".section-index").getBoundingClientRect().bottom + 1;
    const current = visible.filter(link => {
      const section = element(link.hash.slice(1));
      return section.getBoundingClientRect().top <= Math.max(boundary, parseFloat(getComputedStyle(section).scrollMarginTop) || 0) + 1;
    }).at(-1) || visible[0];
    for (const link of links) {
      if (link === current) link.setAttribute("aria-current", "location"); else link.removeAttribute("aria-current");
    }
  };
  addEventListener("scroll", updateSection, {passive: true});
  addEventListener("resize", updateSection);
  load().then(updateSection);
  measure({type: "page_open", view: "review"});
})();
