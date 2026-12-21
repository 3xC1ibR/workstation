"use strict";
(() => {
  const {make, reviewButton, time, moment, elapsed, shortDate, listTitle, fitTitles, conversationLink, createChevron, createReviewMetadata, reviewAge, inlineText, appendReviewContext, pathTitle,
         base, request, measure, DOMAINS, RECOMMENDED, closeAction, choicesFor, responseTarget, respondToItem, tellAgent, markItem,
         responseStatus, createNotNow, createClose, createResponsePanel} = window.StatusControls;
  const reading = window.StatusReading;
  const element = id => document.getElementById(id);
  const root = element("review-root");
  let review = null, signature = "", undo = null, noticeTimer = null, revision = 0, searched = "";
  const WEEK = 7 * 86400e3;
  // Where an item stands is decided by the service (item.place); the page groups by it and decides nothing itself.
  const OPEN_PLACES = new Set(["needs_response", "unread_report", "ongoing"]);
  const ONGOING_STATES = new Set(["on_track", "at_risk", "off_track", "blocked", "paused"]);
  const OFF_COURSE = ["blocked", "off_track", "at_risk"];
  const olderOpen = {decisions: false, reports: false};
  let quietOngoingOpen = false, notNowOpen = false;
  const pending = new Set();
  const filters = {domain: null, maxMinutes: null};

  // Triage state: active item key and index, queue scope, split-sheet state, and per-item drafts.
  let triageActiveKey = null;
  let triageActiveIndex = 0, triageQueueContext = "";
  let triageScope = "needs";
  let triageSplitOpen = false;
  let queueObserver = null, commitObserver = null;
  let lastSheetSrc = "", renderedActiveKey = null, filterDisclosureOpen = false, departingCard = null;
  let clearedCount = 0, stepDirection = "forward";   // items cleared during this visit; the way the next sheet arrives
  const responseStates = new Map();                 // per item: {note, chosen}, so a redraw loses nothing he typed

  const mode = () => document.querySelector('input[name="mode"]:checked')?.value || "triage";
  const setMode = (next, {sync = true} = {}) => {
    const input = document.querySelector(`input[name="mode"][value="${next}"]`);
    if (input) input.checked = true;
    if (next !== "triage" && triageSplitOpen) {
      triageSplitOpen = false;
      lastSheetSrc = "";
    }
    if (sync) syncUrl();
    render();
  };
  const view = () => document.querySelector('input[name="view"]:checked')?.value || "open";
  const plural = (count, noun, many = noun + "s") => `${count} ${count === 1 ? noun : many}`;
  const matches = (query, ...parts) => !query || parts.filter(Boolean).join(" ").toLowerCase().includes(query);
  const STATE_WORDS = {on_track: "On track", at_risk: "At risk", off_track: "Off track", blocked: "Blocked", paused: "Paused", done: "Done"};

  function syncUrl() {
    const params = new URLSearchParams();
    const m = mode();
    if (m !== "triage") params.set("mode", m);
    if (m === "all" && view() !== "open") params.set("view", view());
    if (filters.domain) params.set("domain", filters.domain);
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
  function itemKey(item) {
    if (item.kind === "ask") return `ask-${item.id}`;
    return `${item.kind}-${item.kind === "delivery" ? item.series : item.id}`;
  }

  function itemHref(item) {
    if (item.kind === "ask") return window.StatusAsks.threadLink(item) || "#";
    return item.kind === "delivery" ? `${base}/deliveries/${item.id}` : `${base}/reports/${item.latest}`;
  }

  const itemSession = item => item.kind === "ask" ? window.StatusAsks.ownerOf(item) : responseTarget(item).session;
  const itemResponse = item => item.kind === "delivery" ? item.response : item.triage;

  function itemThreadLink(item) {
    const s = itemSession(item);
    return s ? `agentcoord://thread/${s}` : null;
  }

  // The section an item belongs to wherever it is listed: what it asks first, then what it is.
  function sectionOf(item) {
    if (item.asks) return "decisions";
    return item.kind === "operation" && ONGOING_STATES.has(item.state) ? "ongoing" : "reports";
  }

  function priorityScore(item, now = Date.now()) {
    if (item.kind === "ask") {
      return item.blocking ? 78 : 58;
    }
    let score = 0;
    if (item.deadline) {
      const hours = (Date.parse(item.deadline) - now) / 3600e3;
      if (!Number.isNaN(hours)) {
        if (hours <= 24) score += 55;
        else if (hours <= 72) score += 38;
        else if (hours <= 168) score += 20;
      }
    }
    if (item.impact === "high") score += 30;
    else if (item.impact === "medium") score += 15;
    if (item.kind === "operation") {
      if (item.state === "blocked" || item.state === "off_track") score += 25;
      else if (item.state === "at_risk") score += 15;
      if ((item.ask_count || 0) > 0) score += 20;
      if (item.asks) score += 12;
    } else {
      if (item.reversibility === "irreversible") score += 15;
      else if (item.reversibility === "costly") score += 8;
      if (item.asks) score += 12;
    }
    if (item.unread) score += 5;
    return score;
  }

  // Thread lifecycle never changes the owner's ask priority.
  function compareAsks(a, b) {
    const blocking = Number(Boolean(b.blocking)) - Number(Boolean(a.blocking));
    if (blocking) return blocking;
    const overdue = Number(Boolean(b.overdue || Date.parse(b.deadline || b.due_at) < Date.now()))
      - Number(Boolean(a.overdue || Date.parse(a.deadline || a.due_at) < Date.now()));
    if (overdue) return overdue;
    const deadlineA = Date.parse(a.deadline || a.due_at), deadlineB = Date.parse(b.deadline || b.due_at);
    const dueA = Number.isFinite(deadlineA) ? deadlineA : Infinity;
    const dueB = Number.isFinite(deadlineB) ? deadlineB : Infinity;
    if (dueA !== dueB) return dueA - dueB;
    return (Date.parse(b.created_at) || 0) - (Date.parse(a.created_at) || 0);
  }

  function deadlineFlag(deadline) {
    if (!deadline) return null;
    const ms = Date.parse(deadline);
    if (Number.isNaN(ms)) return null;
    const hours = (ms - Date.now()) / 3600e3;
    if (hours < 0) return flag("Overdue", "flag-attention");
    if (hours <= 168) return flag("Due " + shortDate(deadline), "flag-attention");
    return null;
  }

  function outcomeFlag(item) {
    const status = responseStatus(item);
    if (!status) return item.place === "closed" && !item.unread ? flag("Read", "tone-quiet") : null;
    const response = itemResponse(item);
    const given = item.kind === "delivery" && response && response.version !== item.id
      ? ` on version ${item.response_version_number || "an earlier one"}` : "";
    // An approval or reply the agent was never sent is not shown as settled.
    if (item.response_unsent) return flag(status.label + given + " · not sent", "flag-attention");
    return flag(status.label + given, status.tone === "positive" ? "outcome-accepted" : status.tone === "dismissed" ? "outcome-dismissed" : "flag-state");
  }

  function packetText(tag, text, className) {
    return inlineText(tag, text, className, false);
  }

  function previewText(item) {
    // A row that asks something previews what is asked; a report previews what it found.
    return item.asks ? item.spine?.call || "" : item.spine?.what || item.summary || "";
  }

  function makeSpineElement(item) {
    const spine = item.spine || {};
    const wrap = make("div", null, "triage-spine-wrap");
    const dl = make("dl", null, "spine-card");
    const addRow = (label, value, extraClass = "") => {
      if (!value) return;
      const row = make("div", null, "spine-row" + (extraClass ? " " + extraClass : ""));
      row.dataset.part = label.toLowerCase();
      row.append(make("dt", label), packetText("dd", value));
      dl.append(row);
    };
    addRow("What", spine.what || item.summary);
    addRow("Why", spine.why);
    addRow("Call", spine.call, "spine-row-call");
    wrap.append(dl);

    return wrap;
  }

  function makeSurprisalElement(item) {
    const diff = item.surprisal_diff;
    if (!diff || ((item.version_count || 1) <= 1)) return null;
    const deltas = diff.metric_deltas || [];
    const changes = diff.changes || [];
    if (!deltas.length && !changes.length) return null;
    const sec = make("section", null, "surprisal-diff");
    sec.append(make("h3", "Since last version", "surprisal-heading"));
    if (deltas.length) {
      const strip = make("div", null, "delta-strip");
      for (const d of deltas) {
        const chip = make("span", null, "delta-chip");
        chip.append(make("strong", d.label + " "), `${d.previous} → ${d.current}`);
        strip.append(chip);
      }
      sec.append(strip);
    }
    if (changes.length) {
      const ul = make("ul", null, "surprisal-list");
      for (const c of changes) {
        const li = make("li", c.text);
        li.dataset.direction = c.direction || "neutral";
        ul.append(li);
      }
      sec.append(ul);
    }
    return sec;
  }

  function makeProbeElement(item) {
    const probe = item.probe;
    if (!probe || !Array.isArray(probe.metrics) || !probe.metrics.length) return null;
    const bar = make("div", null, "probe-strip");
    const badge = make("span", probe.alert ? "Probe alert" : "Live probe", probe.alert ? "probe-badge alert" : "probe-badge");
    bar.append(badge);
    for (const m of probe.metrics.slice(0, 4)) {
      const chip = make("span", null, "probe-metric");
      chip.append(make("strong", `${m.label}: `), String(m.value));
      bar.append(chip);
    }
    if (probe.checked_at) {
      const when = stamp(probe.checked_at);
      when.classList.add("probe-time");
      bar.append(when);
    }
    return bar;
  }

  // --- ALL STREAMS ROW BUILDERS ---
  function row({key, kind, state, closed, href, title, flags, excerptNode, at, actionNodes}) {
    const item = make("li", null, "row");
    item.dataset.key = key; item.dataset.state = state; item.dataset.closed = String(Boolean(closed));
    item.dataset.kind = kind;
    const main = make("a", null, "row-main row-open"), titleNode = make("span", listTitle(title), "row-title");
    main.href = href;
    if (state === "unread") main.setAttribute("aria-label", "Unread: " + title);
    main.append(titleNode);
    const details = make("p", null, "row-meta");
    flags.filter(Boolean).forEach((part, index) => { if (index) details.append(" · "); details.append(part); });
    const ageStamp = reviewAge(at);
    if (ageStamp) {
      const age = make("span", null, "row-age"); age.append(" · ", ageStamp.cloneNode(true)); details.append(age);
    }
    details.title = details.textContent;
    main.append(details);
    if (excerptNode) {
      excerptNode.className = "row-preview";
      excerptNode.title = excerptNode.textContent; excerptNode.setAttribute("aria-label", excerptNode.textContent);
      main.append(excerptNode);
    }
    const marker = make("span", null, "marker"); marker.setAttribute("aria-hidden", "true");
    const aside = make("div", null, "row-aside"); if (ageStamp) aside.append(ageStamp);
    const arrow = make("span", "→", "row-arrow"); arrow.setAttribute("aria-hidden", "true");
    const controls = make("div", null, "row-actions");
    for (const node of actionNodes || []) controls.append(node);
    main.append(aside, arrow);
    item.append(marker, main, controls);
    return item;
  }

  function makeActionButton(label, handler, className, disabled) {
    const button = reviewButton(label, className);
    button.disabled = disabled;
    button.onclick = event => { event.stopPropagation(); handler(); };
    return button;
  }

  function buildActions(item) {
    const disabled = pending.has(itemKey(item));
    const nodes = [];
    const save = () => makeActionButton(item.saved_at ? "Saved" : "Save", () => mark(item, {saved: !item.saved_at}), "quiet", disabled);
    if (item.place === "needs_response") {
      const reversibility = item.kind === "delivery" ? item.reversibility : item.primary_decision?.reversibility;
      if (choicesFor(item).some(choice => choice.value === RECOMMENDED) && reversibility !== "irreversible") {
        nodes.push(makeActionButton("Approve", () => act(item, "accept", {choice: RECOMMENDED}), "", disabled));
      }
      nodes.push(createNotNow(until => act(item, "snooze", {until}), disabled));
      nodes.push(createClose(reason => act(item, closeAction(reason), {reason}), disabled));
    } else if (item.place === "unread_report") {
      nodes.push(makeActionButton("Mark read", () => markRead(item), "quiet", disabled), save());
    } else if (item.place === "ongoing") {
      nodes.push(createClose(reason => act(item, closeAction(reason), {reason}), disabled));
    } else if (itemResponse(item)) {
      if (item.response_unsent) nodes.push(makeActionButton("Send to agent", () => resend(item), "quiet", disabled));
      nodes.push(makeActionButton("Reopen", () => act(item, "reopen"), "quiet", disabled));
    } else nodes.push(save());
    return nodes;
  }

  function unifiedRow(item) {
    const closed = item.place === "closed";
    const key = itemKey(item);
    const outcome = OPEN_PLACES.has(item.place) ? null : outcomeFlag(item);
    const isUnread = item.unread && OPEN_PLACES.has(item.place);
    const flags = [createReviewMetadata(item, {outcome})];
    const href = itemHref(item);
    const callText = previewText(item);
    const excerptNode = callText ? inlineText("span", callText) : null;
    const node = row({
      key, kind: item.kind, state: isUnread ? "unread" : "read", closed, href, title: item.title,
      flags, excerptNode, at: item.received_at, actionNodes: buildActions(item)
    });
    node.dataset.readingKind = item.kind === "operation" ? "report" : item.kind;
    node.dataset.readingId = item.kind === "operation" ? item.latest : item.id;
    if (item.kind === "operation") {
      node.dataset.operationState = item.state || "unknown";
      const link = node.querySelector(".row-open"), stateWord = STATE_WORDS[item.state] || "State not reported";
      link.setAttribute("aria-label", `${isUnread ? "Unread: " : ""}${item.title} · ${stateWord}`);
      link.title = `${item.title} · ${stateWord}`;
    }
    window.StatusAsks.appendRelatedLinks(node, item, {compact: true});
    const link = node.querySelector(".row-open");
    const accessible = [link.getAttribute("aria-label") || item.title, callText, item.surprisal_diff ? "Updated" : null].filter(Boolean).join(" · ");
    link.setAttribute("aria-label", accessible); link.title = accessible;
    return node;
  }

  function askReopened(ask, fromUndo = false) {
    const key = `ask-${ask.id}`;
    const openAsk = {...ask, status: "open", resolution: null, resolved_at: null, answer: null, note: null, values: null};
    review.asks.history = (review.asks.history || []).filter(item => item.id !== ask.id);
    review.asks.asks = [...review.asks.asks.filter(item => item.id !== ask.id), openAsk];
    if (fromUndo) {
      clearedCount = Math.max(0, clearedCount - 1);
      if (mode() === "triage") {
        if (triageScope === "withheld") triageScope = "needs";
        stepDirection = "back"; triageActiveKey = key;
      }
    }
    signature = ""; render();
    const restored = document.querySelector(`[data-key="${key}"] .ask-toggle`);
    const closedControl = element("asks").querySelector(".ask-toggle") || (matchMedia("(max-width: 640px)").matches
      ? element("view-select") : document.querySelector('input[name="view"]:checked'));
    (restored?.getClientRects().length ? restored : closedControl)?.focus({preventScroll: true});
    notice("Ask reopened. It’s back in Triage.");
    load(true);
  }

  function askChanged(message, id, {action, undo: reopen} = {}) {
    const key = `ask-${id}`;
    animateResolution(key);
    advanceTriageAfterRemoval(key);
    if (id && triageScope !== "withheld") clearedCount += 1;
    const ask = [...review.asks.asks, ...(review.withheld?.asks || [])].find(item => item.id === id);
    if (ask && action === "dismissed") {
      review.asks.history = [{...ask, withheld: null, status: "resolved", resolution: "dismissed"}, ...(review.asks.history || [])];
    }
    review.asks.asks = review.asks.asks.filter(ask => ask.id !== id);
    if (review.withheld) review.withheld.asks = review.withheld.asks.filter(ask => ask.id !== id);
    signature = ""; render();
    const remaining = currentTriageQueue().length;
    const reverse = reopen && (async () => {
      notice("Reopening ask…");
      try { window.StatusAsks.updateOwnership(ask, await reopen()); }
      catch (error) { notice(error.message, reverse); element("review-undo").focus({preventScroll: true}); return; }
      askReopened(ask, true);
    });
    notice(mode() === "triage" && id ? `${message.split(".")[0]} · ${remaining} left` : message, reverse);
    if (reverse) element("review-undo").focus({preventScroll: true});
    load(true);
  }
  const askRow = (ask, extra = {}) => window.StatusAsks.createAskRow(ask, {changed: askChanged, reopened: askReopened, publicUrl: review.public_url, ...extra});

  function fill(list, items, build) {
    const focused = document.activeElement?.closest?.(".row"), focusKey = list.contains(focused) && focused.dataset.key;
    const focusIndex = focusKey ? [...focused.querySelectorAll("a, button, textarea, summary")].indexOf(document.activeElement) : -1;
    list.replaceChildren(...items.map(build));
    if (focusKey) [...(list.querySelector(`[data-key="${focusKey}"]`)?.querySelectorAll("a, button, textarea, summary") || [])][focusIndex]?.focus({preventScroll: true});
  }

  // --- TRIAGE MODE RENDERER ---
  function reviewItems(source = review) {
    return [
      ...source.deliveries.map(d => ({...d, kind: "delivery"})),
      ...source.operations.map(o => ({...o, kind: "operation"})),
    ];
  }

  function matchingReviewAsks(query, asks = review.asks.asks, {filter = true} = {}) {
    return asks.filter(ask => (!filter || (!filters.domain &&
      (!filters.maxMinutes || (ask.effort_minutes || 1) <= filters.maxMinutes))) &&
      matches(query, ask.title, ask.detail, ask.context, ask.unblocks, ask.project_label, ask.role_name, ask.thread_title, ask.withheld?.reason));
  }

  function withheldQueue(query) {
    if (!review.withheld) return [];
    const asks = matchingReviewAsks(query, review.withheld.asks, {filter: false})
      .map(ask => ({...ask, ask_kind: ask.kind, kind: "ask", received_at: ask.created_at}));
    const items = reviewItems(review.withheld).filter(item => itemMatchesFilters(item, query, {filter: false}));
    return [...asks, ...items].sort((a, b) => Date.parse(b.withheld.at) - Date.parse(a.withheld.at));
  }

  // Two queues. `needsQueue` is everything that waits for a response: Ribbon Field asks, then reports and deliveries
  // that ask something. Only it is counted. `reportQueue` is finished work that asks nothing and has not been read.
  function computeTriageQueue(allItems, asks, query) {
    const matching = allItems.filter(item => itemMatchesFilters(item, query));
    const newest = (a, b) => (Date.parse(b.received_at) || 0) - (Date.parse(a.received_at) || 0);
    const askItems = [...asks].sort(compareAsks).map(a => ({...a, ask_kind: a.kind, kind: "ask", received_at: a.created_at}));
    const needsQueue = [...askItems, ...matching.filter(item => item.place === "needs_response")
      .sort((a, b) => (priorityScore(b) - priorityScore(a)) || newest(a, b))];
    const reportQueue = matching.filter(item => item.place === "unread_report").sort(newest);
    return {needsQueue, reportQueue};
  }

  function currentTriageQueue() {
    if (!review) return [];
    const query = element("review-search").value.trim().toLowerCase();
    if (triageScope === "withheld") return withheldQueue(query);
    const {needsQueue, reportQueue} = computeTriageQueue(reviewItems(), matchingReviewAsks(query), query);
    return triageScope === "reports" ? reportQueue : needsQueue;
  }

  function advanceTriageAfterRemoval(key, queue = currentTriageQueue()) {
    if (key !== triageActiveKey) return;
    const index = queue.findIndex(item => itemKey(item) === key);
    if (index < 0) return;
    const next = queue[index + 1] || queue[index - 1];
    triageActiveKey = next ? itemKey(next) : null;
    triageActiveIndex = Math.max(0, Math.min(index, queue.length - 2));
  }

  function stepTriage(queue, delta) {
    if (!queue.length) return;
    const idx = Math.max(0, queue.findIndex(i => itemKey(i) === triageActiveKey));
    const nextIdx = Math.max(0, Math.min(queue.length - 1, idx + delta));
    stepDirection = delta < 0 ? "back" : "forward";
    triageActiveKey = itemKey(queue[nextIdx]);
    render();
    window.scrollTo(0, 0);
  }

  function openItemInTriage(item, {openSheet = false} = {}) {
    triageActiveKey = itemKey(item);
    triageScope = item.withheld ? "withheld" : item.kind !== "ask" && item.place === "unread_report" ? "reports" : "needs";
    triageSplitOpen = openSheet;
    setMode("triage");
  }

  // Position in the queue as a small graduated meter beneath the count: ten ticks, inked up to the item in hand.
  // It is a reading, never a control, so it stays small and carries no handle.
  const RULE_TICKS = 10;
  function drawRule(count, index) {
    const rule = element("queue-rule");
    while (rule.children.length < RULE_TICKS) rule.append(make("span", null, "tick"));
    // Only the last item fills the meter; any earlier one leaves at least one tick open.
    const reached = !count ? 0 : index >= count - 1 ? RULE_TICKS : Math.min(RULE_TICKS - 1, Math.max(1, Math.round((index + 1) * RULE_TICKS / count)));
    [...rule.children].forEach((tick, position) => { tick.dataset.state = position < reached ? "passed" : "open"; });
    rule.setAttribute("aria-valuemax", String(count));
    rule.setAttribute("aria-valuenow", String(count ? index + 1 : 0));
    rule.setAttribute("aria-valuetext", count ? `${index + 1} of ${count}` : "Queue clear");
  }

  function drawToolbar(queue, index) {
    const scope = element("triage-scope");
    scope.value = triageScope;
    element("triage-position").textContent = queue.length ? `${index + 1} of ${queue.length}` : "";
    element("triage-previous").disabled = !queue.length || index === 0;
    element("triage-next").disabled = !queue.length || index >= queue.length - 1;
    element("triage-toolbar").dataset.empty = String(!queue.length);
    drawRule(queue.length, index);
  }

  function figures(item) {
    const entries = (Array.isArray(item.stats) ? item.stats : []).filter(stat => stat?.label && stat.value != null);
    if (!entries.length) return null;
    const list = make("dl", null, "figures");
    // Short quantities are read value first; qualitative findings keep their label above the sentence.
    list.dataset.numeric = String(entries.every(stat => String(stat.value).length <= 9));
    for (const stat of entries) {
      const cell = make("div", null, "figure");
      cell.append(make("dt", stat.label), make("dd", String(stat.value)));
      list.append(cell);
    }
    return list;
  }

  function holdNotice(item) {
    const notice = make("div", null, "withhold-note");
    const reason = make("p", item.withheld.reason);
    function addDate(label, value) {
      const schedule = make("small", label);
      if (value) {
        const date = make("time", moment(value));
        date.dateTime = value;
        date.title = time(value);
        schedule.append(" ", date);
      }
      reason.append(schedule);
    }
    if (item.withheld.until) addDate("Releases", item.withheld.until);
    if (item.status === "snoozed" || item.place === "not_now") {
      const until = item.kind === "ask" ? item.snoozed_until : itemResponse(item)?.snooze_until;
      addDate(until ? "Not now until" : "Not now", until);
    }
    const button = make("button", "Release now", "secondary");
    button.type = "button";
    const key = itemKey(item);
    button.disabled = pending.has(key);
    button.onclick = async () => {
      const released = await change(key, () => request("/api/withhold-release", {
        kind: item.kind, id: item.kind === "operation" ? item.latest : item.id,
      }), {message: "Released."});
      if (released) element("triage-scope").focus({preventScroll: true});
    };
    notice.append(reason, button);
    return notice;
  }

  function clearState(needsCount, reportCount, filtered) {
    const box = make("div", null, "triage-empty-card");
    const check = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    check.setAttribute("viewBox", "0 0 48 48"); check.setAttribute("aria-hidden", "true"); check.classList.add("queue-clear-check");
    for (const [tag, attributes] of [["circle", {cx: "24", cy: "24", r: "21"}], ["path", {d: "M15 24.5 21.5 31 33.5 18"}]]) {
      const shape = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [name, value] of Object.entries(attributes)) shape.setAttribute(name, value);
      check.append(shape);
    }
    // A search or filter that matches nothing is not an empty queue; the check mark is kept for the real thing.
    if (filtered) box.append(make("h2", "Nothing in this queue matches."));
    else box.append(check, make("h2", {withheld: "Nothing is withheld.", reports: "No reports left to read.", needs: "Nothing needs a response."}[triageScope]));
    if (clearedCount && !filtered && triageScope !== "withheld") box.append(make("p", `${clearedCount} cleared this visit.`, "clear-tally"));
    const actions = make("div", null, "clear-actions");
    const other = (label, scope) => {
      const button = make("button", label, "secondary");
      button.type = "button"; button.onclick = () => { triageScope = scope; triageActiveKey = null; render(); };
      actions.append(button);
    };
    if (triageScope === "needs" && reportCount > 0) other(`Read ${plural(reportCount, "report")}`, "reports");
    if (triageScope === "reports" && needsCount > 0) other(`${plural(needsCount, "item")} ${needsCount === 1 ? "needs" : "need"} a response`, "needs");
    if (triageScope === "withheld") other("Back to triage", "needs");
    else {
      const brief = make("button", "Open Brief", "quiet");
      brief.type = "button"; brief.onclick = () => setMode("brief");
      actions.append(brief);
    }
    box.append(actions);
    return box;
  }

  function renderTriageMode(allItems, asks, query) {
    queueObserver?.disconnect();
    const queueContext = JSON.stringify([triageScope, query, filters]);
    // Changed criteria retain the selected item when it still matches, otherwise start at the first match.
    if (queueContext !== triageQueueContext) { triageActiveIndex = 0; triageQueueContext = queueContext; }
    const {needsQueue, reportQueue} = computeTriageQueue(allItems, asks, query);
    const queue = triageScope === "withheld" ? withheldQueue(query) : triageScope === "reports" ? reportQueue : needsQueue;

    if (!queue.length) {
      reading?.show();
      drawToolbar(queue, 0);
      element("triage-rail").replaceChildren();
      element("triage-split-pane").hidden = true;
      root.dataset.splitOpen = "false"; root.dataset.queue = "clear";
      renderedActiveKey = null;
      const filtered = Boolean(query) || (triageScope !== "withheld" && Object.values(filters).some(Boolean));
      replaceActiveCard(clearState(needsQueue.length, reportQueue.length, filtered));
      return needsQueue.length;
    }
    root.dataset.queue = "open";

    let currentIdx = queue.findIndex(i => itemKey(i) === triageActiveKey);
    if (currentIdx < 0) {
      currentIdx = triageActiveKey === null ? 0 : Math.max(0, Math.min(triageActiveIndex, queue.length - 1));
      triageActiveKey = itemKey(queue[currentIdx]);
    }
    triageActiveIndex = currentIdx;
    const active = queue[currentIdx];
    const activeKey = itemKey(active);
    reading?.show(active.kind === "operation" ? "report" : active.kind, active.kind === "operation" ? active.latest : active.id);
    drawToolbar(queue, currentIdx);

    // Queue (desktop): whole titles, one quiet line, the current item marked by an ink edge.
    const rail = element("triage-rail");
    const railList = make("ol", null, "triage-rail-list");
    queue.forEach(entry => {
      const k = itemKey(entry);
      const li = make("li", null, "triage-rail-item" + (k === activeKey ? " is-active" : ""));
      li.dataset.key = k;
      const btn = make("button", null, "triage-rail-btn");
      btn.type = "button";
      btn.onclick = () => { stepDirection = queue.indexOf(entry) < triageActiveIndex ? "back" : "forward"; triageActiveKey = k; render(); window.scrollTo(0, 0); };
      if (k === activeKey) btn.setAttribute("aria-current", "true");
      const titleSpan = pathTitle(make("span", null, "triage-rail-title"), entry.title);
      const metaSpan = make("span", null, "triage-rail-meta");
      metaSpan.append(createReviewMetadata(entry, {ask: entry.kind === "ask"}));
      metaSpan.title = metaSpan.textContent;
      btn.setAttribute("aria-label", `${entry.title} · ${metaSpan.textContent}`);
      btn.append(titleSpan, metaSpan);
      li.append(btn);
      railList.append(li);
    });
    const previousScroll = rail.querySelector("ol")?.scrollTop || 0;
    rail.replaceChildren(railList);
    railList.scrollTop = previousScroll;
    requestAnimationFrame(() => {
      const selected = railList.querySelector('[aria-current="true"]');
      if (!selected?.isConnected || !rail.getClientRects().length) return;
      const row = selected.parentElement, top = row.offsetTop - railList.offsetTop;
      // Keep a neighbour in view on either side so the next step is never a surprise.
      const margin = row.offsetHeight;
      if (top - margin < railList.scrollTop) railList.scrollTop = Math.max(0, top - margin);
      else if (top + row.offsetHeight + margin > railList.scrollTop + railList.clientHeight) railList.scrollTop = top + row.offsetHeight + margin - railList.clientHeight;
    });
    const activeChanged = activeKey !== renderedActiveKey;
    renderedActiveKey = activeKey;
    const arrive = card => { if (activeChanged) { card.classList.add("is-arriving"); card.dataset.direction = stepDirection; } stepDirection = "forward"; };

    const cardHost = element("triage-card-host");
    const typingInCard = cardHost.contains(document.activeElement) && document.activeElement.matches("textarea, input[type='text']");
    if (active.kind === "ask") {
      // A Ribbon Field ask, answered in place on the sheet. When it names a report or delivery, that item opens
      // beside the response from the same control every other sheet carries.
      const card = make("article", null, "triage-card triage-ask-card");
      const linked = linkedItem(active, active.withheld ? [...allItems, ...reviewItems(review.withheld)] : allItems);
      root.dataset.splitOpen = String(triageSplitOpen && Boolean(linked));   // the ask lays itself out for the columns it will have
      const askMount = make("ol", null, "rows triage-ask-mount");
      askMount.append(askRow(active, {defaultOpen: true, intro: active.withheld ? holdNotice(active) : null,
        metaControl: linked ? inspectToggle(linked.label, false, linked.measure) : null}));
      arrive(card);
      card.append(askMount);
      replaceActiveCard(card);
      renderSplitPane(linked);
      return needsQueue.length;
    }

    const disabled = pending.has(activeKey);
    // Two kinds of sheet. One asks something: approve, reply, not now or close. The other reports finished work:
    // reading it is all it needs, so it offers Next, a reply, and marks for the writers.
    const asksSomething = Boolean(active.asks);
    const card = make("article", null, "triage-card");
    card.dataset.asks = String(asksSomething);
    arrive(card);

    // Header: one line of metadata with the way to the full report, the title, the summary.
    const header = make("header", null, "triage-card-header");
    const metaLine = make("p", null, "triage-card-meta");
    const due = deadlineFlag(active.deadline);
    if (due) metaLine.append(due);
    if (DOMAINS[active.domain]) { if (metaLine.childNodes.length) metaLine.append(" · "); metaLine.append(make("span", DOMAINS[active.domain], "row-domain")); }
    if (active.total_minutes) metaLine.append(`${metaLine.childNodes.length ? " · " : ""}~${active.total_minutes} min`);
    if (active.received_at) {
      if (metaLine.childNodes.length) metaLine.append(" · ");
      metaLine.append(stamp(active.received_at));
    }
    if (active.interactive) metaLine.append(" · ", flag("Interactive", "badge-interactive"));
    const titleEl = make("h2", null, "triage-card-title");
    const titleLink = make("a", active.title);
    titleLink.href = itemHref(active);
    titleEl.append(titleLink);
    const fullLabel = active.posture === "brief" ? "Full brief" : "Full report";
    const inspectBtn = inspectToggle(fullLabel, active.interactive, itemOpenEvent(active));
    const headLine = make("div", null, "triage-card-headline");
    headLine.append(metaLine, inspectBtn);
    header.append(headLine, titleEl);
    const summary = packetText("p", active.spine?.what || active.summary || "", "triage-summary");
    card.append(header);

    // Margin: the figures, the reasoning and what changed. Beside the response on a wide sheet, around it on a phone.
    const packet = makeSpineElement(active);
    packet.querySelector('[data-part="what"]')?.remove();
    // What is asked is stated once, by the question and its choices; the margin keeps only the reasoning.
    if (asksSomething) packet.querySelector('[data-part="call"]')?.remove();
    const numbers = figures(active);
    const callRow = packet.querySelector('[data-part="call"]');
    if (callRow) callRow.parentElement.prepend(callRow);
    const reasoning = packet.querySelector(".spine-row") ? packet : null;
    const probeEl = makeProbeElement(active);
    const diffEl = makeSurprisalElement(active);
    const related = make("div", null, "sheet-related");
    window.StatusAsks.appendRelatedLinks(related, active);

    // Response: the question, what needs him, the choices, a note, then the controls every item shares.
    if (!responseStates.has(activeKey)) responseStates.set(activeKey, {});
    const {panel: actionPanel, commit, utility: utilRow} = createResponsePanel(active, {
      state: responseStates.get(activeKey), disabled,
      send: async (action, extra) => {
        const succeeded = await act(active, action, extra);
        if (succeeded) { responseStates.delete(activeKey); window.scrollTo(0, 0); }
        return succeeded;
      },
      mark: marks => mark(active, marks),
      next: active.withheld ? undefined : async () => { if (await markRead(active)) window.scrollTo(0, 0); },
    });
    const footRow = make("div", null, "sheet-foot");
    const rfHref = itemThreadLink(active);
    if (rfHref) footRow.append(conversationLink(rfHref));
    // On a phone the commitments are a fixed strip; the sheet keeps exactly that much clearance beneath its text.
    requestAnimationFrame(() => {
      if (!commit.isConnected) return;
      commitObserver?.disconnect();
      commitObserver = new ResizeObserver(() => {
        if (!commit.isConnected) { commitObserver.disconnect(); return; }
        if (getComputedStyle(commit).position === "fixed") root.style.setProperty("--strip-clearance", `${commit.getBoundingClientRect().height}px`);
      });
      commitObserver.observe(commit);
    });

    // A phone keeps the commitment within reach in a fixed strip and reads top to bottom:
    // summary, question and choices, then the figures and reasoning. A wide sheet sets those beside the response.
    const columns = make("div", null, "sheet-columns"), main = make("div", null, "sheet-main"), margin = make("aside", null, "sheet-margin");
    const phone = matchMedia("(max-width: 640px)").matches;
    if (summary.textContent.trim()) main.append(summary);
    if (active.withheld) main.prepend(holdNotice(active));
    if (active.plan_summary) main.append(make("p", active.plan_summary, "secondary numeric"));
    // A one-column sheet reads the key figures directly above the question; a wide sheet sets them in the margin after the call.
    const oneColumn = !matchMedia("(min-width: 1184px)").matches;
    if (numbers && oneColumn) main.append(numbers);
    main.append(actionPanel);
    if (reasoning) margin.append(reasoning);
    if (numbers && !oneColumn) margin.append(numbers);
    for (const part of [probeEl, diffEl, related.childNodes.length ? related : null]) if (part) margin.append(part);
    if (footRow.childNodes.length) {
      if (phone || triageSplitOpen) margin.append(footRow);
      else utilRow.append(...footRow.childNodes);
    }
    columns.append(main);
    if (margin.textContent.trim()) columns.append(margin);
    card.append(columns);
    if (!typingInCard || activeChanged) {
      replaceActiveCard(card);
    }

    renderSplitPane({href: itemHref(active), title: active.title});
    return needsQueue.length;
  }

  // The content-free record of a report or delivery being opened in full; the service marks it read.
  const itemOpenEvent = item => ({type: "item_open", view: item.kind === "delivery" ? "delivery" : "operation", item_kind: item.kind,
                                  item: item.kind === "delivery" ? item.id : item.latest});

  // The report or delivery an ask names, as the target of its inspect control: where it opens, what the control says,
  // and the opening to record when the item is in the review.
  function linkedItem(ask, allItems) {
    const related = ask.related_items?.[0];
    if (!related) return null;
    const delivery = related.path.startsWith("/deliveries/");
    const identifier = related.path.split("/").pop();
    const item = allItems.find(entry => delivery ? entry.kind === "delivery" && entry.series === identifier : entry.kind === "operation" && entry.id === identifier);
    return {href: base + related.path, title: related.title, label: delivery ? "Full delivery" : "Full report", measure: item ? itemOpenEvent(item) : null};
  }

  // The outlined control on a sheet's headline that opens its full report beside the response, and closes it again.
  function inspectToggle(fullLabel, interactive, opened) {
    const button = make("button", triageSplitOpen ? `Hide ${fullLabel.toLowerCase()}` : (interactive ? `Interactive & ${fullLabel.toLowerCase()}` : fullLabel), "secondary inspect-toggle");
    button.type = "button";
    if (!triageSplitOpen) {
      const arrow = make("span", "↗", "inspect-arrow"), key = make("kbd", "i");
      arrow.setAttribute("aria-hidden", "true"); key.setAttribute("aria-hidden", "true");
      button.append(arrow, key);
    }
    button.setAttribute("aria-expanded", String(triageSplitOpen));
    button.setAttribute("aria-keyshortcuts", "i");
    button.onclick = () => {
      triageSplitOpen = !triageSplitOpen;
      if (triageSplitOpen && opened) measure(opened);
      render();
    };
    return button;
  }

  // The full report opens beside the response; the item's own page stays one step further. A sheet with nothing to
  // open (an ask that names no report) shows no pane, whatever the inspector's state.
  function renderSplitPane(target) {
    const splitPane = element("triage-split-pane");
    const open = triageSplitOpen && Boolean(target);
    root.dataset.splitOpen = String(open);
    if (!open) {
      splitPane.hidden = true;
      lastSheetSrc = "";
      splitPane.replaceChildren();
      return;
    }
    splitPane.hidden = false;
    const sheetSrc = `${target.href}?sheet=1`;
    if (lastSheetSrc !== sheetSrc || !splitPane.querySelector("iframe")) {
      lastSheetSrc = sheetSrc;
      const bar = make("div", null, "split-pane-bar");
      const backBtn = make("button", "Close report", "quiet split-close-btn");
      backBtn.type = "button";
      backBtn.append(make("kbd", "Esc"));
      backBtn.onclick = () => { triageSplitOpen = false; lastSheetSrc = ""; render(); };
      const fullLink = make("a", "Open standalone page ↗", "quiet-link");
      fullLink.href = target.href;
      bar.append(backBtn, fullLink);
      const frame = make("iframe", null, "split-sheet-frame");
      frame.src = sheetSrc;
      frame.title = "Full report: " + target.title;
      splitPane.replaceChildren(bar, frame);
    }
  }

  // Brief: today's counts as a register that leads to each section, the first asks and decisions, the reports to
  // read, and the ongoing work that is off course. Brief and Triage share the same queues.
  function renderBriefMode(allItems, asks, query) {
    const container = element("mode-brief");
    const {needsQueue, reportQueue} = computeTriageQueue(allItems, asks, query);
    const decisions = needsQueue.filter(item => item.kind !== "ask");
    const askItems = needsQueue.filter(item => item.kind === "ask");
    const ongoing = allItems.filter(item => item.place === "ongoing" && itemMatchesFilters(item, query));
    const alerts = ongoing.filter(item => OFF_COURSE.includes(item.state));
    const hero = make("header", null, "overview-header");
    hero.append(make("p", new Date().toLocaleDateString(undefined, {weekday: "long", month: "short", day: "numeric"}), "brief-kicker"));
    let registerNote = null;
    const register = make("nav", null, "overview-register");
    register.setAttribute("aria-label", "Open work");
    const cell = (count, label, target, detail) => {
      const link = make("a", null, "register-cell");
      link.href = "#" + target;
      link.append(make("span", String(count), "register-count"), make("span", label, "register-label"));
      if (detail) link.append(detail);
      link.onclick = event => { event.preventDefault(); document.getElementById(target)?.scrollIntoView({block: "start"}); };
      register.append(link);
    };
    if (askItems.length) cell(askItems.length, "Needs you", "brief-asks");
    if (decisions.length) cell(decisions.length, "Decisions", "brief-decisions");
    if (reportQueue.length) cell(reportQueue.length, "Reports", "brief-reports");
    if (ongoing.length) {
      const states = make("span", null, "register-states");
      for (const state of OFF_COURSE) {
        const entries = ongoing.filter(item => item.state === state);
        if (!entries.length) continue;
        const word = make("span", `${entries.length} ${STATE_WORDS[state].toLowerCase()}`, "ongoing-summary-link");
        word.dataset.state = state;
        if (states.childNodes.length) states.append(" · ");
        states.append(word);
      }
      cell(ongoing.length, "Ongoing", "brief-ongoing", states.childNodes.length ? states : null);
      // A phone's cell is too narrow for the state words, so the same words sit on one line under the register.
      if (states.childNodes.length) {
        registerNote = make("p", "Ongoing: ", "register-note");
        registerNote.append(...states.cloneNode(true).childNodes);
      }
    }
    const start = make("button", needsQueue.length ? `Triage ${needsQueue.length} items →` : "All clear", "primary");
    start.type = "button"; start.disabled = !needsQueue.length;
    start.onclick = () => { triageActiveKey = null; triageActiveIndex = 0; triageScope = "needs"; setMode("triage"); window.scrollTo(0, 0); };
    hero.append(register, ...(registerNote ? [registerNote] : []), start);
    const left = make("div", null, "brief-column"), right = make("div", null, "brief-column");
    const heading = (label, count) => { const node = make("h2", label, "brief-heading"); node.append(make("span", String(count), "count")); return node; };
    const NOUNS = {decisions: "decisions", asks: "asks", reports: "reports"};
    const addSection = (parent, label, items, kind, limit = items.length) => {
      if (!items.length) return;
      const section = make("section", null, "overview-section overview-" + kind);
      section.id = "brief-" + kind;
      section.append(heading(label, items.length));
      const list = make("ol", null, "overview-list");
      for (const item of items.slice(0, limit)) {
        const entry = make("li", null, "overview-entry");
        const button = make("button", null, "overview-open"); button.type = "button";
        button.onclick = () => { openItemInTriage(item); window.scrollTo(0, 0); };
        const title = pathTitle(make("span", null, "overview-title"), item.title);
        const meta = make("span", null, "overview-meta");
        meta.append(createReviewMetadata(item, {ask: item.kind === "ask"}));
        appendReviewContext(meta, item.received_at || item.created_at);
        // The same row as ongoing work: on a desk the age stands in its own right-hand column before the arrow
        // that says the row opens; a phone keeps the age in the details line.
        const stamp = reviewAge(item.received_at || item.created_at), aside = make("span", null, "row-aside");
        if (stamp) aside.append(stamp);
        const arrow = make("span", "→", "row-arrow"); arrow.setAttribute("aria-hidden", "true");
        button.append(title, aside, arrow, meta);
        const preview = item.kind === "ask" ? "" : previewText(item);
        if (preview) {
          const line = inlineText("span", preview, "overview-recommendation");
          line.title = preview; button.append(line);
        }
        button.setAttribute("aria-label", [item.title, meta.textContent, preview].filter(Boolean).join(" · "));
        entry.append(button);
        if (item.kind !== "ask") window.StatusAsks.appendRelatedLinks(entry, item, {compact: true});
        list.append(entry);
      }
      section.append(list);
      if (items.length > limit) {
        const link = make("a", `All ${items.length} ${NOUNS[kind]}`, "overview-all");
        link.href = `${base}/?mode=all#${kind}`;
        section.append(link);
      }
      parent.append(section);
    };
    // On a desk the left column holds what waits on him and what is off course, the right the work to read.
    addSection(left, "Needs you", askItems, "asks", Math.max(5, asks.filter(item => item.blocking).length));
    addSection(right, "Decisions", decisions, "decisions", 6);
    addSection(right, "Reports to read", reportQueue, "reports", 3);
    if (ongoing.length) {
      const section = make("section", null, "overview-section overview-ongoing");
      section.id = "brief-ongoing";
      const title = heading("Ongoing", ongoing.length);
      section.append(title, make("div", null, "operation-groups"));
      renderOngoing(alerts, query, "open", section);
      title.querySelector(".count").textContent = String(ongoing.length);
      section.hidden = false;
      if (!alerts.length) section.append(make("p", "Nothing ongoing is off course.", "overview-quiet"));
      const link = make("a", `All ${ongoing.length} ongoing`, "overview-all");
      link.href = `${base}/?mode=all#ongoing`;
      section.append(link);
      left.append(section);
    }
    container.replaceChildren(hero, left, right);
  }

  // --- ALL STREAMS RENDERER ---
  // Ongoing work: operations that are still running and ask nothing, grouped by how they are going.
  function renderOngoing(items, query, show, node = element("ongoing")) {
    const container = node.querySelector(".operation-groups");
    const focused = document.activeElement?.closest?.(".row"), focusKey = container.contains(focused) && focused.dataset.key;
    const focusIndex = focusKey ? [...focused.querySelectorAll("a, button, summary")].indexOf(document.activeElement) : -1;
    const summaryFocused = document.activeElement === container.querySelector(".operation-disclosure > summary");
    const collapseQuiet = show === "open" || show === "all";
    const quiet = make("details", null, "operation-disclosure");
    const quietCount = items.filter(item => ["on_track", "paused", "done"].includes(item.state)).length;
    const quietSummary = make("summary", `On track and paused · ${quietCount}`); quietSummary.append(createChevron()); quiet.append(quietSummary);
    quiet.open = Boolean(query) || quietOngoingOpen;
    quiet.ontoggle = () => { if (quiet.isConnected && !query) quietOngoingOpen = quiet.open; };
    const groups = [];
    for (const state of ["blocked", "off_track", "at_risk", "unknown", "on_track", "paused", "done"]) {
      const entries = items.filter(item => (STATE_WORDS[item.state] ? item.state : "unknown") === state)
        .sort((a, b) => (priorityScore(b) - priorityScore(a)) || (Date.parse(b.received_at) - Date.parse(a.received_at)));
      if (!entries.length) continue;
      const group = make("div", null, "operation-group"), heading = make("h3", STATE_WORDS[state] || "State not reported", "operation-subhead");
      heading.dataset.state = state;
      heading.append(make("span", String(entries.length), "count"));
      const list = make("ol", null, "rows");
      fill(list, entries, item => {
        const record = unifiedRow(item);
        if (node !== element("ongoing")) {
          record.id = "brief-ongoing-" + itemKey(item);
          record.querySelector(".row-actions")?.remove();
        }
        return record;
      });
      group.append(heading, list);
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

  function renderNotNow(items, query) {
    const node = element("not-now"), details = node.querySelector(".not-now-disclosure");
    const sorted = [...items].sort((a, b) => (Date.parse(itemResponse(a)?.snooze_until) || 0) - (Date.parse(itemResponse(b)?.snooze_until) || 0));
    fill(details.querySelector(".rows"), sorted, item => unifiedRow(item));
    details.querySelector(".count").textContent = String(sorted.length);
    if (query !== searched) details.open = query ? true : notNowOpen;
    node.hidden = !sorted.length;
    return sorted.length;
  }

  function renderFilters() {
    const bar = element("review-filters");
    const show = element("view-select");
    show.value = view();
    element("view-current").textContent = show.selectedOptions[0].textContent;
    const makeGroup = (label, emptyLabel, entries, active, onSelect) => {
      const group = make("label", null, "filter-group");
      const caption = make("span", label, "filter-caption");
      caption.id = "filter-" + label.toLowerCase().replace(/ /g, "-");
      const select = make("select"); select.setAttribute("aria-labelledby", caption.id);
      group.dataset.active = String(active !== null);
      const any = make("option", emptyLabel); any.value = ""; select.append(any);
      for (const [value, text] of entries) {
        const option = make("option", text); option.value = value;
        option.selected = active === value; select.append(option);
      }
      select.onchange = () => { onSelect(select.value ? entries.find(([value]) => String(value) === select.value)[0] : null); syncUrl(); render(); };
      const chevron = make("span", null, "filter-chevron"); chevron.append(createChevron());
      group.append(caption, select, chevron);
      return group;
    };
    const domainGroup = makeGroup("Domain", "All domains", Object.entries(DOMAINS), filters.domain, value => { filters.domain = value; });
    const timeGroup = makeGroup("Time available", "Any time", [[5, "≤ 5m"], [15, "≤ 15m"]], filters.maxMinutes, value => { filters.maxMinutes = value; });
    const active = [DOMAINS[filters.domain], filters.maxMinutes ? `≤ ${filters.maxMinutes}m` : null].filter(Boolean);
    const narrow = matchMedia("(max-width: 640px)").matches;
    const trigger = make("button", null, "quiet filter-toggle");
    trigger.type = "button"; trigger.setAttribute("aria-controls", "filter-controls");
    trigger.setAttribute("aria-label", active.length ? `Filters, ${active.length} active` : "Filters"); trigger.title = "Filters";
    const glyph = document.createElementNS("http://www.w3.org/2000/svg", "svg"), strokes = document.createElementNS("http://www.w3.org/2000/svg", "path");
    glyph.setAttribute("viewBox", "0 0 16 16"); glyph.setAttribute("aria-hidden", "true"); glyph.classList.add("filter-glyph");
    strokes.setAttribute("d", "M2.5 4.5h11M4.5 8h7M6.5 11.5h3"); glyph.append(strokes); trigger.append(glyph);
    if (active.length) trigger.append(make("span", String(active.length), "count"));
    const controls = make("div", null, "filter-controls"); controls.id = "filter-controls";
    controls.append(domainGroup, timeGroup);
    const disclose = open => { filterDisclosureOpen = open; trigger.setAttribute("aria-expanded", String(open)); controls.dataset.open = String(open); };
    disclose(!narrow || filterDisclosureOpen || active.length > 0);
    trigger.onclick = () => disclose(controls.dataset.open !== "true");
    const disclosure = controls;
    const children = [trigger, disclosure];
    if (active.length) {
      const summary = make("div", null, "filter-summary");
      const clear = make("button", "Clear", "quiet filter-clear");
      clear.type = "button";
      clear.onclick = () => { filters.domain = filters.maxMinutes = null; filterDisclosureOpen = false; syncUrl(); render(); };
      summary.append(clear); controls.append(summary);
    }
    bar.replaceChildren(...children);
  }

  function itemMatchesFilters(item, query, {filter = true} = {}) {
    if (filter && filters.domain && item.domain !== filters.domain) return false;
    if (filter && filters.maxMinutes && (item.total_minutes || 1) > filters.maxMinutes) return false;
    if (!query) return true;
    return matches(query, item.title, item.subject, item.summary, item.spine?.what, item.spine?.why, item.spine?.call,
      item.recommended_default, item.category, DOMAINS[item.domain], item.origin?.agent, item.origin?.workspace, item.withheld?.reason);
  }

  // Independent desktop columns become the same reading and focus order on narrow screens.
  function arrangeRegisters() {
    const wide = matchMedia("(min-width: 1184px)").matches;
    const focused = document.activeElement;
    const place = (parent, nodes, before = null) => {
      for (const node of nodes.filter(Boolean)) if (node.parentElement !== parent) parent.insertBefore(node, before);
    };
    const all = element("mode-all");
    if (wide) {
      place(all.querySelector(".all-main"), [element("asks"), element("reports"), element("not-now")]);
      place(all.querySelector(".all-secondary"), [element("decisions"), element("ongoing")]);
    } else place(all, [element("asks"), element("decisions"), element("reports"), element("ongoing"), element("not-now")], element("review-empty"));
    const brief = element("mode-brief"), columns = brief.querySelectorAll(".brief-column");
    if (columns.length) {
      const sections = ["asks", "decisions", "reports", "ongoing"].map(kind => brief.querySelector(".overview-" + kind));
      if (wide) { place(columns[0], [sections[0], sections[3]]); place(columns[1], [sections[1], sections[2]]); }
      else place(brief, sections);
    }
    if (focused && document.activeElement !== focused && focused.isConnected) focused.focus({preventScroll: true});
  }

  function render() {
    renderFilters();
    if (!review) return;
    const currentMode = mode();
    root.dataset.mode = currentMode;
    element("mode-triage").hidden = currentMode !== "triage";
    element("mode-brief").hidden = currentMode !== "brief";
    element("mode-all").hidden = currentMode !== "all";
    if (currentMode !== "triage") {
      root.dataset.splitOpen = "false";
    }

    const show = view(), query = element("review-search").value.trim().toLowerCase();
    const allItems = reviewItems();
    const matchingAsks = matchingReviewAsks(query).sort(compareAsks);
    const {needsQueue, reportQueue} = computeTriageQueue(allItems, matchingAsks, query);
    const countBadge = element("mode-triage-count");
    // Only what waits for a response is counted. The number sits beside Triage on every screen.
    countBadge.textContent = String(needsQueue.length);
    countBadge.hidden = needsQueue.length === 0;
    const scope = element("triage-scope");
    scope.options[0].textContent = `Needs a response · ${needsQueue.length}`;
    scope.options[1].textContent = `Reports to read · ${reportQueue.length}`;
    const withheldCount = review.withheld ? Object.values(review.withheld).reduce((count, items) => count + items.length, 0) : 0;
    const withheldOption = scope.querySelector('[value="withheld"]');
    if (withheldCount || triageScope === "withheld") {
      const label = `Withheld (${withheldCount})`;
      if (withheldOption) withheldOption.textContent = label;
      else scope.add(new Option(label, "withheld"));
    } else withheldOption?.remove();
    // The words shown are a label the size of its text; the native menu lies over them.
    scope.value = triageScope;
    element("triage-scope-current").textContent = scope.selectedOptions[0].textContent;

    // Render active mode
    if (currentMode === "triage") renderTriageMode(allItems, matchingAsks, query);
    else reading?.show();
    if (currentMode === "brief") {
      renderBriefMode(allItems, matchingAsks, query);
    }

    arrangeRegisters();

    // Also keep All Streams DOM updated when in All mode
    if (currentMode === "all") {
      // All is the complete inventory; holds affect attention, not findability.
      const retainedItems = [...allItems, ...reviewItems(review.withheld || {operations: [], deliveries: []})];
      const retainedAsks = matchingAsks.concat(matchingReviewAsks(query, review.withheld?.asks || []));
      const inView = item => show === "all" ? true
        : show === "open" ? OPEN_PLACES.has(item.place)
        : show === "waiting" ? item.place === "with_agent"
        : show === "saved" ? Boolean(item.saved_at)
        : item.place === "closed";
      const closedAsks = show === "done" || show === "all" ? matchingReviewAsks(query, review.asks.history || []) : [];
      const asks = show === "open" || show === "all" ? retainedAsks.concat(closedAsks) : closedAsks;
      const visible = retainedItems.filter(item => inView(item) && itemMatchesFilters(item, query));
      const notNowItems = show === "open" ? retainedItems.filter(item => item.place === "not_now" && itemMatchesFilters(item, query)) : [];

      const decisions = visible.filter(item => sectionOf(item) === "decisions");
      const reports = visible.filter(item => sectionOf(item) === "reports");
      const ongoing = visible.filter(item => sectionOf(item) === "ongoing");

      const asksNode = element("asks");
      const askLabel = show === "done" ? "Closed asks" : show === "all" ? "Asks" : "Needs you";
      element("asks-heading").firstChild.nodeValue = askLabel + " ";
      document.querySelector('.section-index a[href="#asks"]').firstChild.nodeValue = askLabel + " ";
      fill(asksNode.querySelector(".rows"), asks, askRow);
      asksNode.querySelector(".count").textContent = String(asks.length);
      asksNode.hidden = !asks.length;

      const shown = asks.length
        + renderPrioritySection("decisions", decisions, item => unifiedRow(item), query)
        + renderPrioritySection("reports", reports, item => unifiedRow(item), query)
        + renderNotNow(notNowItems, query)
        + renderOngoing(ongoing, query, show);

      for (const [name, count] of [["asks", asks.length], ["decisions", decisions.length], ["reports", reports.length], ["ongoing", ongoing.length]]) {
        const badge = document.querySelector(`.section-index a[href="#${name}"] .count`);
        if (badge) badge.textContent = String(count);
      }

      const empty = element("review-empty");
      empty.hidden = shown > 0;
      if (!shown) {
        const hasFilters = Boolean(query || filters.domain || filters.maxMinutes);
        const nothing = !allItems.length;
        empty.firstElementChild.textContent = hasFilters ? "No matches"
          : show === "waiting" ? "Nothing is with an agent"
          : show === "saved" ? "Nothing saved"
          : show === "done" ? "Nothing closed yet"
          : nothing ? "No reports or deliveries yet" : "All caught up";
        empty.lastElementChild.textContent = hasFilters ? "Clear the filters or the search to see more."
          : show === "waiting" ? "A reply you send stays here until the agent publishes a new version or finishes its conversation."
          : show === "saved" ? "Save keeps a report here to come back to. Saving sends nothing and moves nothing."
          : show === "done" ? "Items you approve or close, and reports you have read, are kept here."
          : "";
      }
      const sections = [...element("mode-all").querySelectorAll(".review-section")].filter(section => !section.hidden);
      element("mode-all").querySelectorAll(".review-section").forEach(section => section.classList.toggle("is-first-section", section === sections[0]));
      fitTitles();
      updateSection();
    }

    searched = query;
    element("review-source").hidden = review.asks.available || (currentMode === "all" && ["waiting", "saved"].includes(show));
    element("review-source").replaceChildren(...(review.asks.available ? [] : [make("strong", "Asks unavailable. "), review.asks.reason]));

    const matching = allItems.filter(item => itemMatchesFilters(item, query));
    const withAgents = matching.filter(item => item.place === "with_agent").length;
    const offCourse = matching.filter(item => item.place === "ongoing" && OFF_COURSE.includes(item.state)).length;
    const blocking = matchingAsks.filter(ask => ask.blocking).length;
    element("review-counts").textContent = [
      needsQueue.length ? `${plural(needsQueue.length, "item")} ${needsQueue.length === 1 ? "needs" : "need"} a response` + (blocking ? ` (${blocking} blocking)` : "") : null,
      reportQueue.length ? `${plural(reportQueue.length, "report")} to read` : null,
      withAgents ? `${withAgents} with ${withAgents === 1 ? "an agent" : "agents"}` : null,
      offCourse ? `${offCourse} ongoing off course` : null,
    ].filter(Boolean).join(" · ") || (review.asks.available ? "Nothing needs a response" : "");

    document.title = (needsQueue.length ? `(${needsQueue.length}) ` : "") + "Status";
  }

  // The tag of the page code the service had when this page loaded. Nothing he has started is interrupted for it.
  let deployedAssets = null;
  const undisturbed = () => !pending.size && !window.StatusAsks.editing() && !document.activeElement?.matches?.("textarea, input")
    && ![...responseStates.values()].some(state => (state.note || "").trim())
    && !document.querySelector(".triage-snooze[open], .selection-panel:not([hidden])");
  async function load(freshAsks = false) {
    const current = ++revision;
    try {
      const early = !freshAsks && window.StatusReviewPrefetch;
      window.StatusReviewPrefetch = null;
      const result = (early && await early) || await request("/api/review" + (freshAsks ? "?fresh=asks" : ""));
      if (current !== revision) return;
      // The service was deployed since this page loaded: load its page code before anything else is sent from here.
      if (deployedAssets === null) deployedAssets = result.assets || "";
      else if (result.assets && result.assets !== deployedAssets && undisturbed()) { location.reload(); return; }
      failure("");
      element("review-coverage").hidden = !result.unreadable;
      element("review-coverage").textContent = `${plural(result.unreadable, "record")} could not be read. Everything else remains available.`;
      const next = JSON.stringify(result, (key, value) => key === "reading" ? undefined : value);
      if (next !== signature) { signature = next; review = result; render(); }
    } catch (error) { if (current === revision) failure(error.message); }
  }

  function replaceActiveCard(card) {
    const host = element("triage-card-host");
    const existingDeparture = host.querySelector(".is-departing");
    host.replaceChildren(card);
    const snapshot = departingCard || existingDeparture;
    departingCard = null;
    if (snapshot) {
      host.append(snapshot);
      snapshot.addEventListener("animationend", () => snapshot.remove(), {once: true});
      snapshot.addEventListener("animationcancel", () => snapshot.remove(), {once: true});
    }
  }

  function animateResolution(key) {
    if (mode() !== "triage" || key !== triageActiveKey || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const card = element("triage-card-host").firstElementChild;
    if (!card) return;
    const snapshot = card.cloneNode(true);
    snapshot.querySelectorAll("[id], [name]").forEach(node => { node.removeAttribute("id"); node.removeAttribute("name"); });
    snapshot.removeAttribute("id"); snapshot.classList.remove("is-arriving");
    snapshot.classList.add("is-departing"); snapshot.inert = true; snapshot.setAttribute("aria-hidden", "true");
    departingCard = snapshot;
  }

  // Run one change to an item and say what happened. `after` is {message, reverse}, or a function returning it once
  // the change has been made, so the notice can say whether the agent was told. A message advances the queue.
  async function change(key, action, after) {
    if (pending.has(key)) return;
    const queue = currentTriageQueue();
    const countsInTriage = triageScope !== "withheld";
    pending.add(key); revision += 1; render();
    let succeeded = false, actionError = "", message = "";
    try {
      await action(); succeeded = true;
      const result = (typeof after === "function" ? after() : after) || {};
      message = result.message || "";
      if (message) {
        animateResolution(key);
        advanceTriageAfterRemoval(key, queue);
        if (countsInTriage) clearedCount += 1;
      }
      failure("");
      if (message) notice(message, result.reverse ? async () => {
        if (countsInTriage) clearedCount = Math.max(0, clearedCount - 1);
        stepDirection = "back";
        await result.reverse(); triageActiveKey = key; render();
      } : null);
    }
    catch (error) { actionError = error.message; }
    finally { pending.delete(key); signature = ""; await load(); }
    if (succeeded && message && mode() === "triage") {
      const remaining = currentTriageQueue().length;
      element("review-notice").firstElementChild.textContent = `${message.replace(/\.$/, "")} · ${remaining} left`;
    }
    if (actionError) failure(actionError);
    return succeeded;
  }

  // Every response to a report or delivery goes through here. Approve, Done and Reply reach the agent before they
  // are recorded; if sending fails, respondToItem throws, nothing is recorded, and the card stays open with his
  // choice and note. One line says what happened. A response the agent has been sent offers no Undo, because
  // reopening the item here would not take the message back.
  function act(item, action, {choice, note, until, reason, tell} = {}) {
    const target = responseTarget(item);
    let outcome = null;
    const words = {
      accept: "Approved", hold: "Reply recorded", absorb: tell ? "Marked done" : "Closed", dismiss: "Closed",
      snooze: until ? `Not now until ${shortDate(until)}` : "Not now", reopen: "",
    }[action];
    return change(itemKey(item), async () => { outcome = await respondToItem(target, action, {choice, note, until, reason, tell}); }, () => {
      if (!words) return {};
      if (outcome?.told === true) return {message: `${action === "hold" ? "Reply" : words} sent to ${target.agent || "the agent"}.`};
      return {message: words + ".", reverse: () => act(item, "reopen")};
    });
  }

  // Deliver an approval or reply that was recorded without reaching the agent, and record that it arrived.
  function resend(item) {
    const target = responseTarget(item);
    return change(itemKey(item), () => tellAgent(target, itemResponse(item)), {message: `Sent to ${target.agent || "the agent"}.`});
  }

  // Reading is all a report needs. From the card or a row this records the latest version as read.
  function markRead(item) {
    return change(itemKey(item), () => item.kind === "delivery"
      ? request("/api/delivery-response", {id: item.id, action: "read"})
      : request("/api/events", {type: "item_open", view: "review", item_kind: "operation", item: item.latest,
                                narrow: matchMedia("(max-width: 640px)").matches}),
      {message: "Read."});
  }

  // Like, Dislike and Save never move an item, so nothing advances and nothing is announced beyond the control itself.
  async function mark(item, marks) {
    const key = itemKey(item);
    if (pending.has(key)) return;
    pending.add(key);
    try { await markItem(responseTarget(item), marks); failure(""); }
    catch (error) { failure(error.message); }
    finally { pending.delete(key); signature = ""; await load(); }
  }

  document.querySelector("form").onsubmit = event => event.preventDefault();
  element("triage-scope").onchange = event => {
    if ([triageScope, event.target.value].includes("withheld")) {
      triageSplitOpen = false;
      triageActiveKey = null;
    }
    triageScope = event.target.value;
    render();
  };
  element("triage-previous").onclick = () => stepTriage(currentTriageQueue(), -1);
  element("triage-next").onclick = () => stepTriage(currentTriageQueue(), 1);
  for (const selector of document.querySelectorAll(".queue-selector")) selector.append(createChevron());
  // On a phone the five views are one native menu; it drives the same radio group the wide layout shows.
  element("view-select").onchange = event => {
    const input = document.querySelector(`input[name="view"][value="${event.target.value}"]`);
    input.checked = true; input.dispatchEvent(new Event("change"));
  };
  // The shared Feedback form has a fixed place at the foot of the page instead of a floating control.
  const feedback = element("review-feedback");
  feedback.href = new URL("/feedback?application=status", document.querySelector('script[data-application="status"][src$="/sdk/feedback.js"]')?.src || location.origin).href;
  feedback.addEventListener("click", () => { const address = window.PersonalAppFeedback?.url?.(); if (address) feedback.href = address; });
  const parameters = new URLSearchParams(location.search);
  if (["triage", "brief", "all"].includes(parameters.get("mode"))) {
    document.querySelector(`input[name="mode"][value="${parameters.get("mode")}"]`).checked = true;
  } else if (parameters.get("view")) {
    document.querySelector('input[name="mode"][value="all"]').checked = true;
  }
  const requestedView = parameters.get("view") === "later" ? "saved" : parameters.get("view");     // Later became Saved
  if (["open", "waiting", "saved", "done", "all"].includes(requestedView)) {
    document.querySelector(`input[name="view"][value="${requestedView}"]`).checked = true;
  }
  if (parameters.get("domain") && DOMAINS[parameters.get("domain")]) filters.domain = parameters.get("domain");
  if ([5, 15].includes(Number(parameters.get("max_minutes")))) filters.maxMinutes = Number(parameters.get("max_minutes"));

  for (const input of document.querySelectorAll('input[name="mode"]')) input.addEventListener("change", () => {
    if (mode() !== "triage") { triageSplitOpen = false; lastSheetSrc = ""; }
    syncUrl(); render();
  });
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

  // Keyboard shortcuts inside Triage mode (ignored while typing in an input/textarea)
  document.addEventListener("keydown", event => {
    if (mode() !== "triage" || !review) return;
    if (event.metaKey || event.ctrlKey || event.altKey) return;
    if (event.target?.matches?.("input, textarea, select, [contenteditable]")) return;
    const queue = currentTriageQueue();
    if (event.key === "j" || event.key === "ArrowRight") {
      event.preventDefault(); stepTriage(queue, 1);
    } else if (event.key === "k" || event.key === "ArrowLeft") {
      event.preventDefault(); stepTriage(queue, -1);
    } else if (event.key === "i") {
      event.preventDefault();
      const current = queue.find(item => itemKey(item) === triageActiveKey);
      // An ask opens its linked report the same way; one that names none has nothing to open.
      if (current && (current.kind !== "ask" || current.related_items?.length)) { triageSplitOpen = !triageSplitOpen; render(); }
    } else if (event.key === "Escape" && triageSplitOpen) {
      event.preventDefault(); triageSplitOpen = false; lastSheetSrc = ""; render();
    }
  });

  for (const name of Object.keys(olderOpen)) {
    const group = element(name).querySelector(".older");
    group.addEventListener("toggle", () => { if (!element("review-search").value.trim()) olderOpen[name] = group.open; });
  }
  element("not-now").querySelector(".not-now-disclosure").addEventListener("toggle", event => {
    if (!element("review-search").value.trim()) notNowOpen = event.target.open;
  });
  element("review-undo").onclick = () => { const reverse = undo; element("review-notice").hidden = true; undo = null; if (reverse) reverse(); };
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !window.StatusAsks.editing()) load(); });
  const timer = setInterval(() => {
    const typingTriage = document.activeElement?.closest?.("#triage-card-host") && document.activeElement.matches("textarea, input");
    if (!document.hidden && !pending.size && !typingTriage && !window.StatusAsks.editing() && !document.querySelector(".triage-snooze[open], .selection-panel:not([hidden])")) load();
  }, 20000);
  addEventListener("pagehide", () => clearInterval(timer));
  addEventListener("pageshow", event => { if (event.persisted) load(); });
  // Once it is known whether Ribbon Field answers on this Mac, the open card offers only responses that can arrive.
  window.addEventListener("status:ribbon-field", () => { signature = ""; render(); });

  const updateSection = () => {
    if (mode() !== "all") return;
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
  matchMedia("(max-width: 640px)").addEventListener("change", () => { renderFilters(); if (review && mode() === "triage") render(); });
  matchMedia("(min-width: 1184px)").addEventListener("change", () => { if (review && mode() === "triage") render(); });
  matchMedia("(min-width: 1184px)").addEventListener("change", () => { arrangeRegisters(); updateSection(); });
  document.querySelectorAll(".older > summary, .not-now-disclosure > summary").forEach(summary => summary.append(createChevron()));
  function followFragment() {
    const withheld = review?.withheld?.asks.find(ask => `#ask-${ask.id}` === location.hash);
    if (withheld) {
      openItemInTriage({...withheld, kind: "ask"});
      return;
    }
    if (/^#ask-\d+$/.test(location.hash) && mode() !== "all") setMode("all", {sync:false});
    if (mode() === "all" && /^#ask-\d+$/.test(location.hash)) {
      const button = element("asks").querySelector(`[data-key="${location.hash.slice(1)}"] .ask-toggle`);
      if (button) {
        if (button.getAttribute("aria-expanded") === "false") button.click();
        button.focus({preventScroll: true});
        button.scrollIntoView({block: "center"});
      } else if (review?.asks.available) notice("This ask is no longer open.");
    } else if (mode() === "all" && location.hash) {
      const section = element(location.hash.slice(1));
      if (section && !section.hidden) section.scrollIntoView({block: "start"});
    }
    updateSection();
  }
  // The browser emits no hashchange when a reader follows the same link after collapsing its ask.
  document.addEventListener("click", event => {
    const link = event.target.closest?.(".related-links a");
    if (link?.href === location.href && /^#ask-\d+$/.test(location.hash) &&
        !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) followFragment();
  });
  addEventListener("hashchange", followFragment);
  load().then(followFragment);
  window.StatusReview = {
    selectionTarget(node) {
      if (!review || mode() !== "triage") return null;
      const el = node?.nodeType === Node.ELEMENT_NODE ? node : node?.parentElement;
      const card = el?.closest?.("#triage-card-host .triage-card");
      if (!card || card.classList.contains("triage-ask-card")) return null;
      const allItems = reviewItems(triageScope === "withheld" ? review.withheld : review);
      const active = allItems.find(i => itemKey(i) === triageActiveKey);
      const session = active ? itemSession(active) : null;
      if (!active || !session) return null;
      if (active.kind === "delivery") {
        return {
          kind: "delivery",
          view: "review",
          usageKind: "delivery",
          id: active.id,
          session,
          link: "agentcoord://thread/" + session,
          label: `your delivery "${active.title}"` + (active.version_count > 1 ? ` (version ${active.number || active.version_count})` : ""),
          scope: card,
        };
      }
      return {
        kind: "report",
        view: "review",
        usageKind: "operation",
        id: active.latest,
        session,
        link: "agentcoord://thread/" + session,
        label: `your report "${active.title}"` + (active.version_count > 1 ? ` (version ${active.version_count})` : ""),
        scope: card,
      };
    },
  };
  measure({type: "page_open", view: "review"});
})();
