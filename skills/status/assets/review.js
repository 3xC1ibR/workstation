"use strict";
(() => {
  const {make, reviewButton, time, elapsed, shortDate, listTitle, fitTitles, discussLink, createChoices, createLine, createSnooze, createChevron, createReviewMetadata, reviewAge, inlineText, appendReviewContext, pathTitle,
         base, request, measure, sendItemMessage, WORK_TYPES, DOMAINS} = window.StatusControls;
  const element = id => document.getElementById(id);
  const root = element("review-root");
  let review = null, signature = "", undo = null, noticeTimer = null, revision = 0, searched = "";
  const WEEK = 7 * 86400e3;
  const isActionable = item => item.work_type !== "standing" && (item.work_type === "staff_work" || hasDecision(item));
  const olderOpen = {"staff-work": false, explore: false};
  let quietStandingOpen = false, snoozedOpen = false;
  const pending = new Set();
  const filters = {domain: null, workType: null, maxMinutes: null};

  // Triage state: active item key and index, queue scope, split-sheet state, and per-item drafts.
  let triageActiveKey = null;
  let triageActiveIndex = 0, triageQueueContext = "";
  let triageScope = "decisions";
  let triageSplitOpen = false;
  let queueObserver = null, commitObserver = null;
  let lastSheetSrc = "", renderedActiveKey = null, filterDisclosureOpen = false, departingCard = null;
  let clearedCount = 0, stepDirection = "forward";   // items cleared during this visit; the way the next sheet arrives
  const draftNotes = new Map();
  const chosenChoices = new Map();
  const CUSTOM_CHOICE = "__custom__";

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
  const REVERSIBILITY_WORDS = {reversible: "Reversible", costly: "Costly to reverse", irreversible: "Irreversible"};
  const CONFIDENCE_WORDS = {high: "High confidence", moderate: "Moderate confidence", low: "Low confidence"};

  function syncUrl() {
    const params = new URLSearchParams();
    const m = mode();
    if (m !== "triage") params.set("mode", m);
    if (m === "all" && view() !== "open") params.set("view", view());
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
  function itemKey(item) {
    if (item.kind === "ask") return `ask-${item.id}`;
    return `${item.kind}-${item.kind === "delivery" ? item.series : item.id}`;
  }

  function itemHref(item) {
    if (item.kind === "ask") return item.thread_link || "#";
    return item.kind === "delivery" ? `${base}/deliveries/${item.id}` : `${base}/reports/${item.latest}`;
  }

  function itemSession(item) {
    if (item.kind === "ask") return item.session_id || null;
    if (item.kind === "delivery") {
      const m = typeof item.thread === "string" && item.thread.match(/^agentcoord:\/\/thread\/([A-Za-z0-9_-]{1,128})$/);
      return m ? m[1] : (item.origin?.thread_id || null);
    }
    return item.origin?.thread_id || (item.threads?.length ? item.threads[item.threads.length - 1] : null);
  }

  function itemThreadLink(item) {
    const s = itemSession(item);
    return s ? `agentcoord://thread/${s}` : null;
  }

  function itemBucket(item) {
    if (item.kind === "delivery") {
      const r = item.response;
      if (!r) return "open";
      if (r.type === "snoozed") return "snoozed";
      if (r.type === "later") return "later";
      if (r.type === "waiting") return "waiting";
      return item.unread ? "open" : "done";
    }
    const t = item.triage;
    if (!t) return "open";
    if (t.type === "snoozed") return "snoozed";
    if (t.type === "later") return "later";
    if (t.type === "waiting") return "waiting";
    return "done";
  }

  function hasDecision(item) {
    if (item.kind === "ask") return true;
    if (item.kind === "delivery") return Boolean(item.decision || item.recommended_default);
    return Boolean(item.primary_decision || item.decision_count > 0 || item.needs_you_count > 0 || item.ask_count > 0);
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
      if ((item.decision_count || 0) > 0 || (item.needs_you_count || 0) > 0) score += 12;
    } else {
      if (item.reversibility === "irreversible") score += 15;
      else if (item.reversibility === "costly") score += 8;
      if (item.decision || item.recommended_default) score += 12;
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

  function triageOutcomeFlag(item) {
    const t = item.kind === "delivery" ? item.response : item.triage;
    if (!t) return null;
    const given = item.kind === "delivery" && t.version !== item.id
      ? ` version ${item.response_version_number || "earlier"}` : "";
    if (t.type === "accepted") return flag("Accepted" + given, "outcome-accepted");
    if (t.type === "answered") return flag("Answered" + given, "outcome-accepted");
    if (t.type === "absorbed") return flag("Done" + given, "outcome-accepted");
    if (t.type === "waiting") return flag("Waiting on agent", "tone-quiet");
    if (t.type === "later") return flag("Later", "flag-state");
    if (t.type === "snoozed") return flag("Snoozed until " + shortDate(t.snooze_until), "flag-state");
    if (t.type === "dismissed") return flag("Dismissed" + given, "outcome-dismissed");
    return null;
  }

  function buildChoicesForItem(item) {
    if (item.kind === "delivery") {
      const options = item.decision?.options || [];
      return [
        ...(item.recommended_default ? [{value: "recommended_default", label: item.recommended_default, rawLabel: item.recommended_default, tag: "Recommended"}] : []),
        ...options.map(opt => ({value: opt, label: opt, rawLabel: opt})),
      ];
    }
    if (item.kind === "operation" && item.primary_decision) {
      const pd = item.primary_decision;
      const opts = pd.options || [];
      if (!opts.length && pd.recommendation) {
        return [{value: "recommended_default", label: pd.recommendation, rawLabel: pd.recommendation, tag: "Recommended"}];
      }
      const hasRec = opts.some(o => o.recommended);
      const list = opts.map(o => ({
        value: o.recommended ? "recommended_default" : o.label,
        label: o.label + (o.summary ? ` — ${o.summary}` : ""),
        title: o.label,
        detail: o.summary || undefined,
        rawLabel: o.label,
        tag: o.recommended ? "Recommended" : undefined,
      }));
      if (!hasRec && pd.recommendation) {
        list.unshift({value: "recommended_default", label: pd.recommendation, rawLabel: pd.recommendation, tag: "Recommended"});
      }
      return list;
    }
    return [];
  }

  function packetText(tag, text, className) {
    return inlineText(tag, text, className, false);
  }

  function previewText(item) {
    // Rows in the decision sections preview the agent's call; exploratory reads preview their finding.
    return isActionable(item)
      ? item.spine?.call || item.recommended_default || item.primary_decision?.recommendation || ""
      : item.spine?.what || item.summary || "";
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

  function buildActions(item, bucket) {
    const key = itemKey(item);
    const disabled = pending.has(key);
    const nodes = [];
    const act = (action, extra) => item.kind === "delivery" ? respond(item, action, extra) : triageOperation(item, action, extra);
    if (bucket === "open") {
      const canQuickAccept = item.kind === "delivery"
        ? (!item.response && item.recommended_default && item.reversibility !== "irreversible" && item.work_type === "staff_work")
        : (!item.triage && item.primary_decision && item.primary_decision.reversibility !== "irreversible");
      if (canQuickAccept) {
        nodes.push(makeActionButton("Approve", () => act("accept", {choice: "recommended_default"}), "", disabled));
      }
      nodes.push(makeActionButton("Mark done", () => act("absorb"), "quiet", disabled));
      nodes.push(makeActionButton("Later", () => act("later"), "quiet", disabled));
      nodes.push(createSnooze(until => act("snooze", {snooze_until: until}), disabled));
      nodes.push(makeActionButton("Dismiss", () => act("dismiss"), "quiet", disabled));
    } else if (bucket === "later" || bucket === "snoozed" || bucket === "waiting") {
      nodes.push(makeActionButton("Mark done", () => act("absorb"), "quiet", disabled));
      nodes.push(makeActionButton("Reopen", () => act("reopen"), "quiet", disabled));
      nodes.push(makeActionButton("Dismiss", () => act("dismiss"), "quiet", disabled));
    } else {
      nodes.push(makeActionButton("Reopen", () => act("reopen"), "quiet", disabled));
    }
    return nodes;
  }

  function unifiedRow(item) {
    const bucket = itemBucket(item);
    const closed = bucket === "done";
    const key = itemKey(item);
    const outcome = triageOutcomeFlag(item);
    const isUnread = item.unread && bucket === "open";
    const flags = [createReviewMetadata(item, {outcome})];
    const href = itemHref(item);
    const callText = previewText(item);
    const excerptNode = callText ? inlineText("span", callText) : null;
    const node = row({
      key, kind: item.kind, state: isUnread ? "unread" : "read", closed, href, title: item.title,
      flags, excerptNode, at: item.received_at, actionNodes: buildActions(item, bucket)
    });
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

  function askChanged(message, id) {
    const key = `ask-${id}`;
    animateResolution(key);
    advanceTriageAfterRemoval(key);
    if (id) clearedCount += 1;
    review.asks.asks = review.asks.asks.filter(ask => ask.id !== id);
    signature = ""; render();
    const remaining = currentTriageQueue().length;
    notice(mode() === "triage" && id ? `${message.split(".")[0]} · ${remaining} left` : message); load(true);
  }
  const askRow = (ask, extra = {}) => window.StatusAsks.createAskRow(ask, {changed: askChanged, publicUrl: review.public_url, ...extra});

  function fill(list, items, build) {
    const focused = document.activeElement?.closest?.(".row"), focusKey = list.contains(focused) && focused.dataset.key;
    const focusIndex = focusKey ? [...focused.querySelectorAll("a, button, textarea, summary")].indexOf(document.activeElement) : -1;
    list.replaceChildren(...items.map(build));
    if (focusKey) [...(list.querySelector(`[data-key="${focusKey}"]`)?.querySelectorAll("a, button, textarea, summary") || [])][focusIndex]?.focus({preventScroll: true});
  }

  // --- TRIAGE MODE RENDERER ---
  function reviewItems() {
    return [
      ...review.deliveries.map(d => ({...d, kind: "delivery"})),
      ...review.operations.map(o => ({...o, kind: "operation"})),
    ];
  }

  function matchingReviewAsks(query) {
    return review.asks.asks.filter(ask => !filters.domain && !filters.workType &&
      (!filters.maxMinutes || (ask.effort_minutes || 1) <= filters.maxMinutes) &&
      matches(query, ask.title, ask.detail, ask.context, ask.unblocks, ask.project_label, ask.thread_title))
      .sort(compareAsks);
  }

  function computeTriageQueue(allItems, asks, query) {
    const openItems = allItems
      .filter(item => itemBucket(item) === "open" && item.work_type !== "standing" && itemMatchesFilters(item, query));
    const askItems = [...asks].sort(compareAsks).map(a => ({...a, ask_kind: a.kind, kind: "ask", received_at: a.created_at}));
    const decisions = openItems.filter(isActionable).sort((a, b) => (priorityScore(b) - priorityScore(a))
      || ((Date.parse(b.received_at) || 0) - (Date.parse(a.received_at) || 0)));
    const decisionQueue = [...askItems, ...decisions];
    const fullOpenQueue = [
      ...decisionQueue,
      ...openItems.filter(item => !decisionQueue.includes(item))
        .sort((a, b) => (priorityScore(b) - priorityScore(a)) || ((Date.parse(b.received_at) || 0) - (Date.parse(a.received_at) || 0))),
    ];
    return {decisionQueue, fullOpenQueue};
  }

  function currentTriageQueue() {
    const query = element("review-search").value.trim().toLowerCase();
    const {decisionQueue, fullOpenQueue} = computeTriageQueue(reviewItems(), matchingReviewAsks(query), query);
    return triageScope === "all_open" ? fullOpenQueue : decisionQueue;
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
    if (!hasDecision(item) && item.work_type !== "staff_work") {
      triageScope = "all_open";
    }
    triageSplitOpen = openSheet;
    setMode("triage");
  }

  async function sendAndHoldFromTriage(item) {
    const key = itemKey(item);
    if (pending.has(key)) return;
    const text = (draftNotes.get(key) || "").trim();
    if (!text) {
      element("triage-card-host").querySelector(".response-note")?.focus();
      failure("Write what you want changed in the note box, then click Send & Hold.");
      return;
    }
    const session = itemSession(item);
    if (!session) {
      failure("This item has no linked Ribbon Field conversation.");
      return;
    }
    await change(key, async () => {
      await sendItemMessage({
        kind: item.kind === "delivery" ? "delivery" : "report",
        id: item.kind === "delivery" ? item.id : item.latest,
        session,
        label: `${item.kind === "delivery" ? "your delivery" : "your report"} "${item.title}"`,
        text,
      });
      if (item.kind === "delivery") {
        await request("/api/delivery-response", {id: item.id, action: "hold", note: text});
      } else {
        await request("/api/operation-triage", {id: item.latest, action: "hold", note: text});
      }
      draftNotes.delete(key);
    }, "Sent to agent & moved to Waiting.", () => (item.kind === "delivery" ? respond(item, "reopen") : triageOperation(item, "reopen")));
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

  function clearState(decisionCount, openCount, filtered) {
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
    else box.append(check, make("h2", "Nothing needs you."));
    if (clearedCount && !filtered) box.append(make("p", `${clearedCount} cleared this visit.`, "clear-tally"));
    const actions = make("div", null, "clear-actions");
    if (triageScope === "decisions" && openCount > 0) {
      const browse = make("button", `Browse ${plural(openCount, "prototype or read", "prototypes & reads")}`, "secondary");
      browse.type = "button"; browse.onclick = () => { triageScope = "all_open"; render(); };
      actions.append(browse);
    }
    const brief = make("button", "Open Brief", "quiet");
    brief.type = "button"; brief.onclick = () => setMode("brief");
    actions.append(brief);
    box.append(actions);
    return box;
  }

  function renderTriageMode(allItems, asks, query) {
    queueObserver?.disconnect();
    const queueContext = JSON.stringify([triageScope, query, filters]);
    // Changed criteria retain the selected item when it still matches, otherwise start at the first match.
    if (queueContext !== triageQueueContext) { triageActiveIndex = 0; triageQueueContext = queueContext; }
    const {decisionQueue, fullOpenQueue} = computeTriageQueue(allItems, asks, query);
    const queue = triageScope === "all_open" ? fullOpenQueue : decisionQueue;

    if (!queue.length) {
      drawToolbar(queue, 0);
      element("triage-rail").replaceChildren();
      element("triage-split-pane").hidden = true;
      root.dataset.splitOpen = "false"; root.dataset.queue = "clear";
      renderedActiveKey = null;
      replaceActiveCard(clearState(decisionQueue.length, fullOpenQueue.length, Boolean(query) || Object.values(filters).some(Boolean)));
      return decisionQueue.length;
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
      // A Ribbon Field ask, answered in place on the sheet.
      const card = make("article", null, "triage-card triage-ask-card");
      const askMount = make("ol", null, "rows triage-ask-mount");
      askMount.append(askRow(active, {defaultOpen: true}));
      arrive(card);
      card.append(askMount);
      replaceActiveCard(card);
      element("triage-split-pane").hidden = true;
      root.dataset.splitOpen = "false";
      return decisionQueue.length;
    }

    const disabled = pending.has(activeKey);
    const card = make("article", null, "triage-card");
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
    const inspectBtn = make("button", triageSplitOpen ? "Hide full report" : (active.interactive ? "Interactive & full report" : "Full report"), "secondary inspect-toggle");
    inspectBtn.type = "button";
    if (!triageSplitOpen) {
      const arrow = make("span", "↗", "inspect-arrow"), key = make("kbd", "i");
      arrow.setAttribute("aria-hidden", "true"); key.setAttribute("aria-hidden", "true");
      inspectBtn.append(arrow, key);
    }
    inspectBtn.setAttribute("aria-expanded", String(triageSplitOpen));
    inspectBtn.setAttribute("aria-keyshortcuts", "i");
    inspectBtn.onclick = () => {
      triageSplitOpen = !triageSplitOpen;
      if (triageSplitOpen) {
        measure({
          type: "item_open",
          view: active.kind === "delivery" ? "delivery" : "operation",
          item_kind: active.kind,
          item: active.kind === "delivery" ? active.id : active.latest,
        });
      }
      render();
    };
    const headLine = make("div", null, "triage-card-headline");
    headLine.append(metaLine, inspectBtn);
    header.append(headLine, titleEl);
    const summary = packetText("p", active.spine?.what || active.summary || "", "triage-summary");
    card.append(header);

    // Margin: the figures, the reasoning and what changed. Beside the response on a wide sheet, around it on a phone.
    const packet = makeSpineElement(active);
    packet.querySelector('[data-part="what"]')?.remove();
    const numbers = figures(active);
    // The agent's call leads its reasoning.
    const callRow = packet.querySelector('[data-part="call"]');
    if (callRow) callRow.parentElement.prepend(callRow);
    const reasoning = packet.querySelector(".spine-row") ? packet : null;
    const probeEl = makeProbeElement(active);
    const diffEl = makeSurprisalElement(active);
    const related = make("div", null, "sheet-related");
    window.StatusAsks.appendRelatedLinks(related, active);

    // Response: the question, the choices, a note, then one solid button.
    const actionPanel = make("section", null, "triage-action-panel");
    const pd = active.kind === "operation" ? active.primary_decision : null;
    const questionText = active.kind === "delivery" ? active.decision?.question : pd?.question;
    if (questionText) actionPanel.append(make("h3", questionText, "decision-question"));
    const rev = active.kind === "delivery" ? active.reversibility : pd?.reversibility;
    const conf = active.kind === "delivery" ? active.confidence : pd?.confidence;
    const risk = [REVERSIBILITY_WORDS[rev], CONFIDENCE_WORDS[conf]].filter(Boolean);
    if (risk.length) actionPanel.append(make("p", risk.join(" · "), "decision-meta"));

    const choices = buildChoicesForItem(active);
    if (!chosenChoices.has(activeKey) && choices.length) {
      chosenChoices.set(activeKey, choices[0].value);
    }
    const displayChoices = choices.length ? [...choices, {value: CUSTOM_CHOICE, label: "Custom response"}] : [];
    const currentChoice = chosenChoices.has(activeKey) ? chosenChoices.get(activeKey) : null;
    const session = itemSession(active);
    const isCustomChoice = val => !choices.length || !val || val === CUSTOM_CHOICE;
    const placeholderFor = val => isCustomChoice(val)
      ? "Write your response to resolve this"
      : (session ? "Note or changes for the agent" : "Note for the agent");
    let noteField = null, primaryBtn = null, holdBtn = null, doneBtn = null;
    // Work that offers no choice is finished by reading it: Mark done is its solid button until words are
    // written, and then Send, which sits with the note, takes the weight.
    const openEnded = !choices.length;
    const syncPrimaryControls = () => {
      const current = chosenChoices.get(activeKey);
      const custom = isCustomChoice(current);
      const hasText = Boolean((draftNotes.get(activeKey) || "").trim());
      if (noteField) noteField.placeholder = placeholderFor(current);
      if (primaryBtn) {
        primaryBtn.textContent = custom ? "Send" : "Approve";
        primaryBtn.disabled = disabled || (custom && !hasText);
        if (openEnded) primaryBtn.className = hasText ? "primary" : "secondary";
      }
      if (doneBtn) doneBtn.className = hasText ? "secondary" : "primary";
      if (openEnded && primaryBtn) primaryBtn.dataset.armed = String(hasText);
    };
    if (displayChoices.length) {
      actionPanel.append(createChoices(`triage-choice-${activeKey}`, "Decision options", displayChoices, currentChoice, disabled, val => {
        chosenChoices.set(activeKey, val);
        syncPrimaryControls();
        if (isCustomChoice(val)) noteField?.focus();
      }));
    }

    const noteVal = draftNotes.get(activeKey) || "";
    noteField = createLine("response-note", noteVal, placeholderFor(currentChoice), "Note for the agent", 4000, text => {
      draftNotes.set(activeKey, text);
      syncPrimaryControls();
    });
    noteField.disabled = disabled;
    noteField.addEventListener("keydown", event => {
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && primaryBtn && !primaryBtn.disabled) {
        event.preventDefault();
        primaryBtn.click();
      }
    });
    const composer = make("div", null, "ask-composer"), composerFooter = make("div", null, "ask-composer-footer");
    composer.append(noteField, composerFooter);
    actionPanel.append(composer);

    const finishTriageAction = fn => async () => {
      const succeeded = await fn();
      if (succeeded !== false) {
        window.scrollTo(0, 0);
      }
    };
    const act = (action, extra = {}) => {
      const note = (draftNotes.get(activeKey) || "").trim() || undefined;
      const payload = {...extra, ...(note ? {note} : {})};
      const call = active.kind === "delivery" ? () => respond(active, action, payload) : () => triageOperation(active, action, payload);
      return finishTriageAction(async () => {
        const succeeded = await call();
        if (succeeded) { draftNotes.delete(activeKey); chosenChoices.delete(activeKey); }
        return succeeded;
      })();
    };
    const sendFreeTextAnswer = () => finishTriageAction(async () => {
      const text = (draftNotes.get(activeKey) || "").trim();
      if (!text) { noteField?.focus(); return false; }
      return change(activeKey, async () => {
        if (active.kind === "delivery") {
          await request("/api/delivery-response", {id: active.id, action: "answer", note: text});
        } else {
          await request("/api/operation-triage", {id: active.latest, action: "answer", note: text});
        }
        if (session) {
          await sendItemMessage({
            kind: active.kind === "delivery" ? "delivery" : "report",
            id: active.kind === "delivery" ? active.id : active.latest,
            session,
            label: `${active.kind === "delivery" ? "your delivery" : "your report"} "${active.title}"`,
            text,
            mode: "answer",
          }).catch(() => {});
        }
        draftNotes.delete(activeKey);
        chosenChoices.delete(activeKey);
      }, "Answered.", () => (active.kind === "delivery" ? respond(active, "reopen") : triageOperation(active, "reopen")));
    })();

    // Send & Hold is the second commitment: it sends the note and waits for the agent, and stands beside the first.
    if (session) {
      holdBtn = make("button", "Send & Hold", "secondary");
      holdBtn.type = "button"; holdBtn.disabled = disabled;
      holdBtn.setAttribute("aria-describedby", "send-hold-outcome");
      holdBtn.title = "Send & Hold sends your note and moves this to Waiting until the agent revises it.";
      holdBtn.onclick = () => sendAndHoldFromTriage(active);
      const outcome = make("p", "Send & Hold sends your note and moves this to Waiting until the agent revises it.", "send-hold-outcome visually-hidden");
      outcome.id = "send-hold-outcome"; actionPanel.append(outcome);
    }

    const commit = make("div", null, "triage-commit");
    const btnRow = make("div", null, "triage-primary-buttons");
    primaryBtn = make("button", isCustomChoice(currentChoice) ? "Send" : "Approve", "primary");
    primaryBtn.type = "button";
    primaryBtn.onclick = () => {
      const chosenVal = chosenChoices.get(activeKey);
      if (isCustomChoice(chosenVal)) {
        sendFreeTextAnswer();
        return;
      }
      const matched = choices.find(c => c.value === chosenVal);
      const choiceArg = chosenVal === "recommended_default" ? "recommended_default" : (matched?.rawLabel || chosenVal);
      act("accept", {choice: choiceArg});
    };
    if (openEnded) {
      doneBtn = make("button", "Mark done", "primary");
      doneBtn.type = "button"; doneBtn.disabled = disabled; doneBtn.onclick = () => act("absorb");
      composerFooter.append(primaryBtn); btnRow.append(doneBtn);
    } else btnRow.append(primaryBtn);
    if (holdBtn) btnRow.append(holdBtn);
    syncPrimaryControls();

    const utilRow = make("div", null, "triage-utility-buttons"), footRow = make("div", null, "sheet-foot");
    const addUtil = (parent, label, handler) => {
      const b = reviewButton(label, "quiet");
      b.disabled = disabled; b.onclick = handler;
      parent.append(b);
    };
    addUtil(utilRow, "Later", () => act("later"));
    utilRow.append(createSnooze(until => act("snooze", {snooze_until: until}), disabled));
    if (!openEnded) addUtil(utilRow, "Mark done", () => act("absorb"));
    addUtil(footRow, "Dismiss", () => act("dismiss"));
    const rfHref = itemThreadLink(active);
    if (rfHref) { const link = discussLink(rfHref); link.textContent = "Discuss ↗"; footRow.append(link); }
    commit.append(btnRow, utilRow);
    actionPanel.append(commit);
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
    // A one-column sheet reads the key figures directly above the question; a wide sheet sets them in the margin after the call.
    const oneColumn = !matchMedia("(min-width: 1184px)").matches;
    if (numbers && oneColumn) main.append(numbers);
    main.append(actionPanel);
    if (reasoning) margin.append(reasoning);
    if (numbers && !oneColumn) margin.append(numbers);
    for (const part of [probeEl, diffEl, related.childNodes.length ? related : null]) if (part) margin.append(part);
    if (phone || triageSplitOpen) margin.append(footRow);
    else utilRow.append(...footRow.childNodes);
    columns.append(main);
    if (margin.textContent.trim()) columns.append(margin);
    card.append(columns);
    if (!typingInCard || activeChanged) {
      replaceActiveCard(card);
    }

    // The full report opens beside the response; the item's own page stays one step further.
    const splitPane = element("triage-split-pane");
    root.dataset.splitOpen = String(triageSplitOpen);
    if (triageSplitOpen) {
      splitPane.hidden = false;
      const sheetSrc = `${itemHref(active)}?sheet=1`;
      if (lastSheetSrc !== sheetSrc || !splitPane.querySelector("iframe")) {
        lastSheetSrc = sheetSrc;
        const bar = make("div", null, "split-pane-bar");
        const backBtn = make("button", "Close report", "quiet split-close-btn");
        backBtn.type = "button";
        backBtn.append(make("kbd", "Esc"));
        backBtn.onclick = () => { triageSplitOpen = false; lastSheetSrc = ""; render(); };
        const fullLink = make("a", "Open standalone page ↗", "quiet-link");
        fullLink.href = itemHref(active);
        bar.append(backBtn, fullLink);
        const frame = make("iframe", null, "split-sheet-frame");
        frame.src = sheetSrc;
        frame.title = "Full report: " + active.title;
        splitPane.replaceChildren(bar, frame);
      }
    } else {
      splitPane.hidden = true;
      lastSheetSrc = "";
      splitPane.replaceChildren();
    }

    return decisionQueue.length;
  }

  // Brief: today's counts as a register that leads to each section, the first asks and decisions, and the
  // standing monitors that are off course. Brief and Triage share the same queue and ranked decisions.
  function renderBriefMode(allItems, asks, query) {
    const container = element("mode-brief");
    const {decisionQueue, fullOpenQueue} = computeTriageQueue(allItems, asks, query);
    const decisions = decisionQueue.filter(item => item.kind !== "ask");
    const askItems = decisionQueue.filter(item => item.kind === "ask");
    const explore = fullOpenQueue.filter(item => !decisionQueue.includes(item));
    const standing = allItems.filter(item => item.work_type === "standing" && itemBucket(item) === "open" && itemMatchesFilters(item, query));
    const alerts = standing.filter(item => ["blocked", "off_track", "at_risk"].includes(item.state));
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
    if (explore.length) cell(explore.length, "Explore", "brief-explore");
    if (standing.length) {
      const states = make("span", null, "register-states");
      for (const state of ["blocked", "off_track", "at_risk"]) {
        const entries = standing.filter(item => item.state === state);
        if (!entries.length) continue;
        const word = make("span", `${entries.length} ${STATE_WORDS[state].toLowerCase()}`, "standing-summary-link");
        word.dataset.state = state;
        if (states.childNodes.length) states.append(" · ");
        states.append(word);
      }
      cell(standing.length, "Standing", "brief-standing", states.childNodes.length ? states : null);
      // A phone's cell is too narrow for the state words, so the same words sit on one line under the register.
      if (states.childNodes.length) {
        registerNote = make("p", "Standing: ", "register-note");
        registerNote.append(...states.cloneNode(true).childNodes);
      }
    }
    const start = make("button", decisionQueue.length ? `Triage ${decisionQueue.length} items →` : "All clear", "primary");
    start.type = "button"; start.disabled = !decisionQueue.length;
    start.onclick = () => { triageActiveKey = null; triageActiveIndex = 0; triageScope = "decisions"; setMode("triage"); window.scrollTo(0, 0); };
    hero.append(register, ...(registerNote ? [registerNote] : []), start);
    const left = make("div", null, "brief-column"), right = make("div", null, "brief-column");
    const heading = (label, count) => { const node = make("h2", label, "brief-heading"); node.append(make("span", String(count), "count")); return node; };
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
        // The same row as a standing monitor: on a desk the age stands in its own right-hand column before the arrow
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
        const link = make("a", `All ${items.length} ${kind === "decisions" ? "decisions" : kind === "asks" ? "asks" : "exploratory items"}`, "overview-all");
        link.href = `${base}/?mode=all#${kind === "decisions" ? "staff-work" : kind === "asks" ? "asks" : "explore"}`;
        section.append(link);
      }
      parent.append(section);
    };
    // On a desk the left column holds what waits on him and what is off course, the right the work to read.
    addSection(left, "Needs you", askItems, "asks", Math.max(5, asks.filter(item => item.blocking).length));
    addSection(right, "Staff work ready for decision", decisions, "decisions", 6);
    addSection(right, "Prototypes & exploratory", explore, "explore", 3);
    if (standing.length) {
      const section = make("section", null, "overview-section overview-standing");
      section.id = "brief-standing";
      const title = heading("Standing", standing.length);
      section.append(title, make("div", null, "operation-groups"));
      renderStanding(alerts, query, "open", section);
      title.querySelector(".count").textContent = String(standing.length);
      section.hidden = false;
      if (!alerts.length) section.append(make("p", "Every monitor is on track.", "overview-quiet"));
      const link = make("a", `All ${standing.length} monitors`, "overview-all");
      link.href = `${base}/?mode=all#standing`;
      section.append(link);
      left.append(section);
    }
    container.replaceChildren(hero, left, right);
  }

  // --- ALL STREAMS RENDERER ---
  function renderStanding(items, query, show, node = element("standing")) {
    const container = node.querySelector(".operation-groups");
    const focused = document.activeElement?.closest?.(".row"), focusKey = container.contains(focused) && focused.dataset.key;
    const focusIndex = focusKey ? [...focused.querySelectorAll("a, button, summary")].indexOf(document.activeElement) : -1;
    const summaryFocused = document.activeElement === container.querySelector(".operation-disclosure > summary");
    const collapseQuiet = show === "open" || show === "all";
    const quiet = make("details", null, "operation-disclosure");
    const quietCount = items.filter(item => ["on_track", "paused", "done"].includes(item.state)).length;
    const quietSummary = make("summary", `On track and done · ${quietCount}`); quietSummary.append(createChevron()); quiet.append(quietSummary);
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
      const list = make("ol", null, "rows");
      fill(list, entries, item => {
        const record = unifiedRow(item);
        if (node !== element("standing")) {
          record.id = "brief-standing-" + itemKey(item);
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

  function renderSnoozed(items, query) {
    const node = element("snoozed"), details = node.querySelector(".snoozed-disclosure");
    const sorted = [...items].sort((a, b) => {
      const ta = (a.kind === "delivery" ? a.response?.snooze_until : a.triage?.snooze_until) || "";
      const tb = (b.kind === "delivery" ? b.response?.snooze_until : b.triage?.snooze_until) || "";
      return (Date.parse(ta) || 0) - (Date.parse(tb) || 0);
    });
    fill(details.querySelector(".rows"), sorted, item => unifiedRow(item));
    details.querySelector(".count").textContent = String(sorted.length);
    if (query !== searched) details.open = query ? true : snoozedOpen;
    node.hidden = !sorted.length;
    return sorted.length;
  }

  function renderFilters() {
    const bar = element("review-filters");
    element("view-select").value = view();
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
    const typeGroup = makeGroup("Work type", "Any work", Object.entries(WORK_TYPES), filters.workType, value => { filters.workType = value; });
    const timeGroup = makeGroup("Time available", "Any time", [[5, "≤ 5m"], [15, "≤ 15m"]], filters.maxMinutes, value => { filters.maxMinutes = value; });
    const active = [DOMAINS[filters.domain], WORK_TYPES[filters.workType], filters.maxMinutes ? `≤ ${filters.maxMinutes}m` : null].filter(Boolean);
    const narrow = matchMedia("(max-width: 640px)").matches;
    const trigger = make("button", null, "quiet filter-toggle");
    trigger.type = "button"; trigger.setAttribute("aria-controls", "filter-controls");
    trigger.setAttribute("aria-label", active.length ? `Filters, ${active.length} active` : "Filters"); trigger.title = "Filters";
    const glyph = document.createElementNS("http://www.w3.org/2000/svg", "svg"), strokes = document.createElementNS("http://www.w3.org/2000/svg", "path");
    glyph.setAttribute("viewBox", "0 0 16 16"); glyph.setAttribute("aria-hidden", "true"); glyph.classList.add("filter-glyph");
    strokes.setAttribute("d", "M2.5 4.5h11M4.5 8h7M6.5 11.5h3"); glyph.append(strokes); trigger.append(glyph);
    if (active.length) trigger.append(make("span", String(active.length), "count"));
    const controls = make("div", null, "filter-controls"); controls.id = "filter-controls";
    controls.append(domainGroup, typeGroup, timeGroup);
    const disclose = open => { filterDisclosureOpen = open; trigger.setAttribute("aria-expanded", String(open)); controls.dataset.open = String(open); };
    disclose(!narrow || filterDisclosureOpen || active.length > 0);
    trigger.onclick = () => disclose(controls.dataset.open !== "true");
    const disclosure = controls;
    const children = [trigger, disclosure];
    if (active.length) {
      const summary = make("div", null, "filter-summary");
      const clear = make("button", "Clear", "quiet filter-clear");
      clear.type = "button";
      clear.onclick = () => { filters.domain = filters.workType = filters.maxMinutes = null; filterDisclosureOpen = false; syncUrl(); render(); };
      summary.append(clear); controls.append(summary);
    }
    bar.replaceChildren(...children);
  }

  function itemMatchesFilters(item, query) {
    if (filters.domain && item.domain !== filters.domain) return false;
    if (filters.workType && item.work_type !== filters.workType) return false;
    if (filters.maxMinutes && (item.total_minutes || 1) > filters.maxMinutes) return false;
    if (!query) return true;
    return matches(query, item.title, item.subject, item.summary, item.spine?.what, item.spine?.why, item.spine?.call,
      item.recommended_default, item.category, DOMAINS[item.domain], WORK_TYPES[item.work_type],
      item.origin?.agent, item.origin?.workspace);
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
      place(all.querySelector(".all-main"), [element("asks"), element("explore"), element("snoozed")]);
      place(all.querySelector(".all-secondary"), [element("staff-work"), element("standing")]);
    } else place(all, [element("asks"), element("staff-work"), element("explore"), element("standing"), element("snoozed")], element("review-empty"));
    const brief = element("mode-brief"), columns = brief.querySelectorAll(".brief-column");
    if (columns.length) {
      const sections = ["asks", "decisions", "explore", "standing"].map(kind => brief.querySelector(".overview-" + kind));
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
    const matchingAsks = matchingReviewAsks(query);
    const {decisionQueue} = computeTriageQueue(allItems, matchingAsks, query);
    const countBadge = element("mode-triage-count");
    // The queue's size sits beside Triage on every screen, so the tab never changes width between places.
    countBadge.textContent = String(decisionQueue.length);
    countBadge.hidden = decisionQueue.length === 0;

    // Render active mode
    if (currentMode === "triage") renderTriageMode(allItems, matchingAsks, query);
    if (currentMode === "brief") {
      renderBriefMode(allItems, matchingAsks, query);
    }

    arrangeRegisters();

    // Also keep All Streams DOM updated when in All mode
    if (currentMode === "all") {
      const inView = item => {
        const bucket = itemBucket(item);
        if (show === "all") return true;
        if (show === "open") return bucket === "open";
        if (show === "waiting") return bucket === "waiting";
        if (show === "later") return bucket === "later";
        return bucket === "done";
      };
      const hideAsks = show !== "open" && show !== "all" || Boolean(filters.workType) || Boolean(filters.domain);
      const asks = hideAsks ? [] : matchingAsks;
      const visible = allItems.filter(item => inView(item) && itemMatchesFilters(item, query));
      const snoozedItems = show === "open" ? allItems.filter(item => itemBucket(item) === "snoozed" && itemMatchesFilters(item, query)) : [];

      const staffWork = visible.filter(isActionable);
      const explore = visible.filter(item => item.work_type !== "standing" && !isActionable(item));
      const standing = visible.filter(item => item.work_type === "standing");

      const asksNode = element("asks");
      fill(asksNode.querySelector(".rows"), asks, askRow);
      asksNode.querySelector(".count").textContent = String(asks.length);
      asksNode.hidden = !asks.length;

      const shown = asks.length
        + renderPrioritySection("staff-work", staffWork, item => unifiedRow(item), query)
        + renderPrioritySection("explore", explore, item => unifiedRow(item), query)
        + renderSnoozed(snoozedItems, query)
        + renderStanding(standing, query, show);

      for (const [name, count] of [["asks", asks.length], ["staff-work", staffWork.length], ["explore", explore.length], ["standing", standing.length]]) {
        const badge = document.querySelector(`.section-index a[href="#${name}"] .count`);
        if (badge) badge.textContent = String(count);
      }

      const empty = element("review-empty");
      empty.hidden = shown > 0;
      if (!shown) {
        const hasFilters = Boolean(query || filters.domain || filters.workType || filters.maxMinutes);
        const nothing = !allItems.length;
        empty.firstElementChild.textContent = hasFilters ? "No matches"
          : show === "waiting" ? "Nothing waiting on agents"
          : show === "later" ? "Reading list is empty"
          : show === "done" ? "No completed items yet"
          : nothing ? "No reports or deliveries yet" : "All reviewed";
        empty.lastElementChild.textContent = hasFilters ? "Clear active filters or search terms to see more items."
          : show === "waiting" ? "Items where you clicked Send & Hold stay here until the agent publishes an updated version."
          : show === "later" ? "Use Later on prototypes or deep reads to keep them out of your immediate queue."
          : show === "done" ? "Items you approve, answer, mark done, or dismiss are kept here."
          : "";
      }
      const sections = [...element("mode-all").querySelectorAll(".review-section")].filter(section => !section.hidden);
      element("mode-all").querySelectorAll(".review-section").forEach(section => section.classList.toggle("is-first-section", section === sections[0]));
      fitTitles();
      updateSection();
    }

    searched = query;
    element("review-source").hidden = review.asks.available || (currentMode === "all" && (show === "done" || show === "later" || show === "waiting"));
    element("review-source").replaceChildren(...(review.asks.available ? [] : [make("strong", "Asks unavailable. "), review.asks.reason]));

    const openItems = allItems.filter(item => itemBucket(item) === "open" && itemMatchesFilters(item, query));
    const openDecisions = openItems.filter(isActionable).length;
    const openExplore = openItems.filter(item => item.work_type !== "standing" && !isActionable(item)).length;
    const waitingTotal = allItems.filter(item => itemBucket(item) === "waiting").length;
    const openStandingAlert = openItems.filter(item => item.work_type === "standing" && ["blocked", "off_track", "at_risk"].includes(item.state)).length;
    const blocking = matchingAsks.filter(ask => ask.blocking).length;
    element("review-counts").textContent = [
      matchingAsks.length ? plural(matchingAsks.length, "ask") + (blocking ? ` (${blocking} blocking)` : "") : null,
      openDecisions ? plural(openDecisions, "decision") + " ready" : null,
      openExplore ? plural(openExplore, "prototype or read", "prototypes & reads") : null,
      waitingTotal ? `${waitingTotal} waiting on agent` : null,
      openStandingAlert ? plural(openStandingAlert, "standing alert") : null,
    ].filter(Boolean).join(" · ") || (review.asks.available ? "Nothing is waiting for you" : "");

    const badgeCount = decisionQueue.length;
    document.title = (badgeCount ? `(${badgeCount}) ` : "") + "Status";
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

  async function change(key, action, message, reverse) {
    if (pending.has(key)) return;
    const queue = currentTriageQueue();
    pending.add(key); revision += 1; render();
    let succeeded = false, actionError = "";
    try { await action(); succeeded = true; if (message) {
      animateResolution(key);
      advanceTriageAfterRemoval(key, queue);
      clearedCount += 1;
    } failure(""); if (message) notice(message, reverse ? async () => {
      clearedCount = Math.max(0, clearedCount - 1); stepDirection = "back";
      await reverse(); triageActiveKey = key; render();
    } : null); }
    catch (error) { actionError = error.message; }
    finally { pending.delete(key); signature = ""; await load(); }
    if (succeeded && message && mode() === "triage") {
      const remaining = currentTriageQueue().length;
      const outcome = message.replace(/\.$/, "");
      element("review-notice").firstElementChild.textContent = `${outcome} · ${remaining} left`;
    }
    if (actionError) failure(actionError);
    return succeeded;
  }

  function respond(delivery, action, extra = {}) {
    const message = {
      accept: "Accepted.",
      answer: "Answered.",
      absorb: "Marked done.",
      hold: "Sent to agent & moved to Waiting.",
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
      accept: "Decision accepted.",
      answer: "Answered.",
      absorb: "Marked done.",
      hold: "Sent to agent & moved to Waiting.",
      later: "Moved to Later.",
      snooze: extra.snooze_until ? `Snoozed until ${shortDate(extra.snooze_until)}.` : "Snoozed.",
      dismiss: "Dismissed until its next version.",
      reopen: "",
    }[action];
    return change("operation-" + operation.id, () => request("/api/operation-triage", {id: operation.latest, action, ...extra}),
      message, action === "reopen" ? null : () => triageOperation(operation, "reopen"));
  }

  document.querySelector("form").onsubmit = event => event.preventDefault();
  element("triage-scope").onchange = event => { triageScope = event.target.value; render(); };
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
  feedback.href = `https://${["127.0.0.1", "localhost", "[::1]"].includes(location.hostname) ? "rs-macbook-pro.tailffa31c.ts.net" : location.hostname}:8447/feedback?application=status`;
  feedback.addEventListener("click", () => { const address = window.PersonalAppFeedback?.url?.(); if (address) feedback.href = address; });
  const parameters = new URLSearchParams(location.search);
  if (["triage", "brief", "all"].includes(parameters.get("mode"))) {
    document.querySelector(`input[name="mode"][value="${parameters.get("mode")}"]`).checked = true;
  } else if (parameters.get("view")) {
    document.querySelector('input[name="mode"][value="all"]').checked = true;
  }
  if (["open", "waiting", "later", "done", "all"].includes(parameters.get("view"))) {
    document.querySelector(`input[name="view"][value="${parameters.get("view")}"]`).checked = true;
  }
  if (parameters.get("domain") && DOMAINS[parameters.get("domain")]) filters.domain = parameters.get("domain");
  if (parameters.get("work_type") && WORK_TYPES[parameters.get("work_type")]) filters.workType = parameters.get("work_type");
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
      if (current && current.kind !== "ask") { triageSplitOpen = !triageSplitOpen; render(); }
    } else if (event.key === "Escape" && triageSplitOpen) {
      event.preventDefault(); triageSplitOpen = false; lastSheetSrc = ""; render();
    }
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
  const timer = setInterval(() => {
    const typingTriage = document.activeElement?.closest?.("#triage-card-host") && document.activeElement.matches("textarea, input");
    if (!document.hidden && !pending.size && !typingTriage && !window.StatusAsks.editing() && !document.querySelector(".triage-snooze[open], .selection-panel:not([hidden])")) load();
  }, 20000);
  addEventListener("pagehide", () => clearInterval(timer));
  addEventListener("pageshow", event => { if (event.persisted) load(); });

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
  document.querySelectorAll(".older > summary, .snoozed-disclosure > summary").forEach(summary => summary.append(createChevron()));
  function followFragment() {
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
      const allItems = [
        ...review.deliveries.map(d => ({...d, kind: "delivery"})),
        ...review.operations.map(o => ({...o, kind: "operation"})),
      ];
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
