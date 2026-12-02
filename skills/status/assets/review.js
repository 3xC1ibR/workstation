"use strict";
(() => {
  const {make, time, elapsed, shortDate, listTitle, fitTitles, discussLink, createChoices, createLine, createSnooze,
         base, request, measure, sendItemMessage, WORK_TYPES, DOMAINS} = window.StatusControls;
  const element = id => document.getElementById(id);
  const root = element("review-root");
  let review = null, signature = "", undo = null, noticeTimer = null, revision = 0, searched = "";
  const WEEK = 7 * 86400e3;
  const olderOpen = {"staff-work": false, explore: false};
  let quietStandingOpen = false, snoozedOpen = false;
  const pending = new Set();
  const filters = {domain: null, workType: null, maxMinutes: null};

  // Triage state: active item key, scope ("decisions" vs "all_open"), split-sheet open state, and per-item drafts.
  let triageActiveKey = null;
  let triageScope = "decisions";
  let triageSplitOpen = false;
  let lastSheetSrc = "";
  const draftNotes = new Map();
  const chosenChoices = new Map();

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
  function excerpt(text, lead) {
    if (!text) return null;
    const node = make("span", null, "row-excerpt" + (lead ? " row-recommendation" : ""));
    if (lead) node.append(make("strong", lead + " "));
    node.append(text);
    return node;
  }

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
      if (item.thread_closed) return 12;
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
    if (t.type === "waiting") return flag("Waiting on agent", "flag-attention");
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

  function makeSpineElement(item) {
    const spine = item.spine || {};
    const wrap = make("div", null, "triage-spine-wrap");
    const dl = make("dl", null, "spine-card");
    const addRow = (label, value, extraClass = "") => {
      if (!value) return;
      const row = make("div", null, "spine-row" + (extraClass ? " " + extraClass : ""));
      row.append(make("dt", label), make("dd", value));
      dl.append(row);
    };
    addRow("What", spine.what || item.summary);
    addRow("Why", spine.why);
    addRow("Call", spine.call, "spine-row-call");
    wrap.append(dl);

    if (Array.isArray(item.stats) && item.stats.length) {
      const statsDl = make("dl", null, "spine-stats");
      for (const s of item.stats) {
        if (!s?.label || s.value == null) continue;
        const chip = make("div", null, "spine-stat");
        chip.append(make("dt", s.label), make("dd", String(s.value)));
        statsDl.append(chip);
      }
      if (statsDl.children.length) wrap.append(statsDl);
    }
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
    const key = itemKey(item);
    const disabled = pending.has(key);
    const nodes = [];
    const act = (action, extra) => item.kind === "delivery" ? respond(item, action, extra) : triageOperation(item, action, extra);
    if (bucket === "open") {
      const canQuickAccept = item.kind === "delivery"
        ? (!item.response && item.recommended_default && item.reversibility !== "irreversible" && item.work_type === "staff_work")
        : (!item.triage && item.primary_decision && item.primary_decision.reversibility !== "irreversible");
      if (canQuickAccept) {
        nodes.push(makeActionButton("Do it", () => act("accept", {choice: "recommended_default"}), "", disabled));
      }
      nodes.push(makeActionButton("Absorb", () => act("absorb"), "quiet", disabled));
      nodes.push(makeActionButton("Later", () => act("later"), "quiet", disabled));
      nodes.push(createSnooze(until => act("snooze", {snooze_until: until}), disabled));
      nodes.push(makeActionButton("Dismiss", () => act("dismiss"), "quiet", disabled));
    } else if (bucket === "later" || bucket === "snoozed" || bucket === "waiting") {
      nodes.push(makeActionButton("Absorb", () => act("absorb"), "quiet", disabled));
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
    const domainWord = DOMAINS[item.domain] ? flag(DOMAINS[item.domain], "row-domain") : null;
    const isUnread = item.unread && bucket === "open";
    const flags = [];
    if (outcome) flags.push(outcome);
    if (bucket === "open") {
      const due = deadlineFlag(item.deadline);
      if (due) flags.push(due);
      if (item.interactive) flags.push(flag("Interactive", "row-domain"));
      if (item.surprisal_diff) flags.push(flag("Updated", "flag-attention"));
    }
    if (domainWord) flags.push(domainWord);

    const href = itemHref(item);
    const callText = item.spine?.call || item.recommended_default || item.primary_decision?.recommendation;
    const whatText = item.spine?.what || item.summary;
    const excerptNode = (bucket === "open" && callText)
      ? excerpt(callText, "Call:")
      : excerpt(whatText);
    const node = row({
      key, kind: item.kind, state: isUnread ? "unread" : "read", closed, href, title: item.title,
      flags, excerptNode, at: item.received_at, actionNodes: buildActions(item, bucket)
    });
    if (item.kind === "operation") {
      node.dataset.operationState = item.state || "unknown";
      const link = node.querySelector(".row-title"), stateWord = STATE_WORDS[item.state] || "State not reported";
      link.setAttribute("aria-label", `${isUnread ? "Unread: " : ""}${item.title} · ${stateWord}`);
      link.title = `${item.title} · ${stateWord}`;
    }
    return node;
  }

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

  // --- TRIAGE MODE RENDERER ---
  function computeTriageQueue(allItems, asks, query) {
    const openItems = allItems
      .filter(item => itemBucket(item) === "open" && item.work_type !== "standing" && itemMatchesFilters(item, query));
    const askItems = asks.map(a => ({...a, kind: "ask", received_at: a.created_at}));
    const decisionQueue = [
      ...openItems.filter(item => item.work_type === "staff_work" || hasDecision(item)),
      ...askItems,
    ].sort((a, b) => (priorityScore(b) - priorityScore(a)) || ((Date.parse(b.received_at) || 0) - (Date.parse(a.received_at) || 0)));
    const fullOpenQueue = [
      ...decisionQueue,
      ...openItems.filter(item => !decisionQueue.includes(item))
        .sort((a, b) => (priorityScore(b) - priorityScore(a)) || ((Date.parse(b.received_at) || 0) - (Date.parse(a.received_at) || 0))),
    ];
    return {decisionQueue, fullOpenQueue};
  }

  function stepTriage(queue, delta) {
    if (!queue.length) return;
    const idx = Math.max(0, queue.findIndex(i => itemKey(i) === triageActiveKey));
    const nextIdx = Math.max(0, Math.min(queue.length - 1, idx + delta));
    triageActiveKey = itemKey(queue[nextIdx]);
    render();
  }

  function openItemInTriage(item, {openSheet = false} = {}) {
    triageActiveKey = itemKey(item);
    if (!hasDecision(item) && item.work_type !== "staff_work") {
      triageScope = "all_open";
    }
    triageSplitOpen = openSheet;
    setMode("triage");
  }

  async function sendAndHoldFromTriage(item, queue, currentIdx) {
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
    const nextItem = queue[currentIdx + 1] || queue[currentIdx - 1] || null;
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
      if (nextItem) triageActiveKey = itemKey(nextItem);
    }, "Sent to agent & moved to Waiting.", () => (item.kind === "delivery" ? respond(item, "reopen") : triageOperation(item, "reopen")));
  }

  function renderTriageMode(allItems, asks, query) {
    const {decisionQueue, fullOpenQueue} = computeTriageQueue(allItems, asks, query);
    const queue = triageScope === "all_open" ? fullOpenQueue : decisionQueue;

    // Toolbar
    const toolbar = element("triage-toolbar");
    const scopeGroup = make("div", null, "triage-scope-pills");
    const makeScopeBtn = (val, label) => {
      const btn = make("button", label, "filter-pill");
      btn.type = "button";
      btn.setAttribute("aria-pressed", String(triageScope === val));
      btn.onclick = () => { triageScope = val; render(); };
      return btn;
    };
    scopeGroup.append(
      makeScopeBtn("decisions", `Decisions & asks · ${decisionQueue.length}`),
      makeScopeBtn("all_open", `All open · ${fullOpenQueue.length}`)
    );

    const navInfo = make("div", null, "triage-stepper");
    if (!queue.length) {
      toolbar.replaceChildren(scopeGroup);
      element("triage-rail").replaceChildren();
      element("triage-split-pane").hidden = true;
      root.dataset.splitOpen = "false";
      const emptyBox = make("div", null, "triage-empty-card");
      if (triageScope === "decisions" && fullOpenQueue.length > 0) {
        emptyBox.append(
          make("h2", "All decisions and asks cleared"),
          make("p", `${plural(fullOpenQueue.length, "prototype or read", "prototypes & reads")} remain open if you want to browse them.`)
        );
        const switchBtn = make("button", `Browse ${fullOpenQueue.length} prototypes & reads →`, "primary");
        switchBtn.type = "button";
        switchBtn.onclick = () => { triageScope = "all_open"; render(); };
        emptyBox.append(switchBtn);
      } else {
        emptyBox.append(
          make("h2", "Triage queue is clear"),
          make("p", "Nothing is waiting on a decision right now.")
        );
        const briefBtn = make("button", "Open Daily Brief", "quiet");
        briefBtn.type = "button";
        briefBtn.onclick = () => setMode("brief");
        emptyBox.append(briefBtn);
      }
      element("triage-card-host").replaceChildren(emptyBox);
      return decisionQueue.length;
    }

    let currentIdx = queue.findIndex(i => itemKey(i) === triageActiveKey);
    if (currentIdx < 0) {
      currentIdx = 0;
      triageActiveKey = itemKey(queue[0]);
    }
    const active = queue[currentIdx];
    const activeKey = itemKey(active);

    const prevBtn = make("button", "← Prev", "quiet");
    prevBtn.type = "button"; prevBtn.disabled = currentIdx === 0;
    prevBtn.onclick = () => stepTriage(queue, -1);
    const posLabel = make("span", `${currentIdx + 1} of ${queue.length}`, "triage-position");
    const nextBtn = make("button", "Next →", "quiet");
    nextBtn.type = "button"; nextBtn.disabled = currentIdx >= queue.length - 1;
    nextBtn.onclick = () => stepTriage(queue, 1);
    navInfo.append(prevBtn, posLabel, nextBtn);
    toolbar.replaceChildren(scopeGroup, navInfo);

    // Queue Rail (Desktop)
    const rail = element("triage-rail");
    const railList = make("ol", null, "triage-rail-list");
    queue.forEach((entry, idx) => {
      const k = itemKey(entry);
      const li = make("li", null, "triage-rail-item" + (k === activeKey ? " is-active" : ""));
      const btn = make("button", null, "triage-rail-btn");
      btn.type = "button";
      btn.onclick = () => { triageActiveKey = k; render(); };
      const titleSpan = make("span", entry.title, "triage-rail-title");
      const metaSpan = make("span", null, "triage-rail-meta");
      const dom = entry.kind === "ask" ? "Ask" : (DOMAINS[entry.domain] || "Item");
      metaSpan.append(`${idx + 1}. ${dom}`);
      if (entry.deadline) {
        const df = deadlineFlag(entry.deadline);
        if (df) metaSpan.append(" · ", df);
      }
      btn.append(titleSpan, metaSpan);
      li.append(btn);
      railList.append(li);
    });
    rail.replaceChildren(railList);

    // Active Card
    const cardHost = element("triage-card-host");
    const typingInCard = cardHost.contains(document.activeElement) && document.activeElement.matches("textarea, input[type='text']");
    if (active.kind === "ask") {
      // Ribbon Field live ask rendered inside Triage card
      const card = make("article", null, "triage-card");
      const header = make("header", null, "triage-card-header");
      const metaLine = make("p", null, "triage-card-meta");
      metaLine.append(flag(active.blocking ? "Blocking ask" : "Ask", active.blocking ? "flag-blocking" : "flag-needs"));
      if (active.project_label) metaLine.append(" · ", active.project_label);
      if (active.created_at) metaLine.append(" · ", stamp(active.created_at));
      header.append(metaLine);
      const askMount = make("ol", null, "rows triage-ask-mount");
      const builtAsk = askRow(active);
      builtAsk.dataset.open = "true";
      const detail = builtAsk.querySelector(".ask-detail");
      if (detail) detail.hidden = false;
      askMount.append(builtAsk);
      card.append(header, askMount);
      cardHost.replaceChildren(card);
      element("triage-split-pane").hidden = true;
      root.dataset.splitOpen = "false";
      return decisionQueue.length;
    }

    const disabled = pending.has(activeKey);
    const card = make("article", null, "triage-card");

    // 1. Clean 1-line Header
    const header = make("header", null, "triage-card-header");
    const metaLine = make("p", null, "triage-card-meta");
    if (DOMAINS[active.domain]) metaLine.append(make("span", DOMAINS[active.domain], "row-domain"));
    if (active.received_at) {
      if (metaLine.childNodes.length) metaLine.append(" · ");
      metaLine.append(stamp(active.received_at));
    }
    const due = deadlineFlag(active.deadline);
    if (due) { metaLine.append(" · ", due); }
    if (active.interactive) {
      metaLine.append(" · ", flag("Interactive app", "badge-interactive"));
    }
    const titleEl = make("h2", null, "triage-card-title");
    const titleLink = make("a", active.title);
    titleLink.href = itemHref(active);
    titleEl.append(titleLink);
    header.append(metaLine, titleEl);
    card.append(header);

    // 2. Structured ~55w Spine (What / Why / Call + optional stats)
    card.append(makeSpineElement(active));

    // 3. Conditional Live Probe Strip (P08) & Conditional Surprisal Diff (05)
    const probeEl = makeProbeElement(active);
    if (probeEl) card.append(probeEl);
    const diffEl = makeSurprisalElement(active);
    if (diffEl) card.append(diffEl);

    // 4. Unified Decision & Steer Controls
    const actionPanel = make("section", null, "triage-action-panel");
    const pd = active.kind === "operation" ? active.primary_decision : null;
    const questionText = active.kind === "delivery" ? active.decision?.question : pd?.question;
    if (questionText) {
      actionPanel.append(make("p", questionText, "decision-question"));
    }
    const rev = active.kind === "delivery" ? active.reversibility : pd?.reversibility;
    const conf = active.kind === "delivery" ? active.confidence : pd?.confidence;
    if (rev || conf) {
      const riskLine = make("p", null, "decision-meta");
      if (rev && REVERSIBILITY_WORDS[rev]) {
        const rSpan = make("span", REVERSIBILITY_WORDS[rev], rev === "irreversible" ? "tone-critical" : rev === "costly" ? "tone-attention" : "tone-quiet");
        riskLine.append(rSpan);
      }
      if (conf && CONFIDENCE_WORDS[conf]) {
        if (riskLine.childNodes.length) riskLine.append(" · ");
        riskLine.append(make("span", CONFIDENCE_WORDS[conf], conf === "low" ? "tone-attention" : "tone-quiet"));
      }
      actionPanel.append(riskLine);
    }

    const choices = buildChoicesForItem(active);
    if (!chosenChoices.has(activeKey) && choices.length) {
      chosenChoices.set(activeKey, choices[0].value);
    }
    const currentChoice = chosenChoices.get(activeKey) ?? null;
    if (choices.length > 1) {
      actionPanel.append(createChoices(`triage-choice-${activeKey}`, "Decision options", choices, currentChoice, disabled, val => {
        chosenChoices.set(activeKey, val);
      }));
    }

    const session = itemSession(active);
    const notePlaceholder = session
      ? "Note for the agent (or write changes needed and click Send & Hold)"
      : "Note for the agent";
    const noteVal = draftNotes.get(activeKey) || "";
    const noteField = createLine("response-note", noteVal, notePlaceholder, "Note for the agent", 4000, text => {
      draftNotes.set(activeKey, text);
    });
    noteField.disabled = disabled;
    actionPanel.append(noteField);

    const nextInQueue = queue[currentIdx + 1] || queue[currentIdx - 1] || null;
    const advanceAfter = fn => async () => {
      const nextKey = nextInQueue ? itemKey(nextInQueue) : null;
      await fn();
      if (nextKey) triageActiveKey = nextKey;
    };
    const act = (action, extra = {}) => {
      const note = (draftNotes.get(activeKey) || "").trim() || undefined;
      const payload = {...extra, ...(note ? {note} : {})};
      const call = active.kind === "delivery" ? () => respond(active, action, payload) : () => triageOperation(active, action, payload);
      return advanceAfter(async () => {
        draftNotes.delete(activeKey);
        await call();
      })();
    };

    const btnRow = make("div", null, "triage-primary-buttons");
    if (choices.length) {
      const doBtn = make("button", "Do it", "primary");
      doBtn.type = "button"; doBtn.disabled = disabled;
      doBtn.onclick = () => {
        const chosenVal = chosenChoices.get(activeKey);
        if (!chosenVal) { actionPanel.querySelector(".choice input")?.focus(); return; }
        const matched = choices.find(c => c.value === chosenVal);
        const choiceArg = chosenVal === "recommended_default" ? "recommended_default" : (matched?.rawLabel || chosenVal);
        act("accept", {choice: choiceArg});
      };
      btnRow.append(doBtn);
    }
    if (session) {
      const holdBtn = make("button", "Send & Hold", choices.length ? "secondary" : "primary");
      holdBtn.type = "button"; holdBtn.disabled = disabled;
      holdBtn.title = "Send your note to the agent in Ribbon Field and hold out of Open until updated";
      holdBtn.onclick = () => sendAndHoldFromTriage(active, queue, currentIdx);
      btnRow.append(holdBtn);
    }
    const inspectBtn = make("button", triageSplitOpen ? "Hide full report" : (active.interactive ? "Open interactive & report ◫" : "Inspect full report ◫"), "secondary inspect-toggle");
    inspectBtn.type = "button";
    inspectBtn.setAttribute("aria-expanded", String(triageSplitOpen));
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
    btnRow.append(inspectBtn);
    actionPanel.append(btnRow);

    const utilRow = make("div", null, "triage-utility-buttons");
    const addUtil = (label, handler) => {
      const b = make("button", label, "quiet");
      b.type = "button"; b.disabled = disabled; b.onclick = handler;
      utilRow.append(b);
    };
    addUtil("Absorb", () => act("absorb"));
    addUtil("Later", () => act("later"));
    utilRow.append(createSnooze(until => act("snooze", {snooze_until: until}), disabled));
    addUtil("Dismiss", () => act("dismiss"));
    const rfHref = itemThreadLink(active);
    if (rfHref) utilRow.append(discussLink(rfHref));
    actionPanel.append(utilRow);

    card.append(actionPanel);
    if (!typingInCard) {
      cardHost.replaceChildren(card);
    }

    // 5. Full-Width Split Sheet (#triage-split-pane)
    const splitPane = element("triage-split-pane");
    root.dataset.splitOpen = String(triageSplitOpen);
    if (triageSplitOpen) {
      splitPane.hidden = false;
      const sheetSrc = `${itemHref(active)}?sheet=1`;
      if (lastSheetSrc !== sheetSrc || !splitPane.querySelector("iframe")) {
        lastSheetSrc = sheetSrc;
        const bar = make("div", null, "split-pane-bar");
        const backBtn = make("button", "← Close report", "quiet split-close-btn");
        backBtn.type = "button";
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

  // --- MORNING / DAILY BRIEF RENDERER ---
  function renderBriefMode(allItems, asks, query) {
    const container = element("mode-brief");
    const openItems = allItems.filter(item => itemBucket(item) === "open" && itemMatchesFilters(item, query));
    const decisions = openItems.filter(item => item.work_type === "staff_work" || hasDecision(item))
      .sort((a, b) => priorityScore(b) - priorityScore(a));
    const explore = openItems.filter(item => !decisions.includes(item) && (item.work_type === "prototype" || item.work_type === "exploratory"))
      .sort((a, b) => priorityScore(b) - priorityScore(a));
    const standing = allItems.filter(item => item.work_type === "standing" && itemBucket(item) !== "done");
    const deltas = openItems.filter(item => {
      const sd = item.surprisal_diff;
      if (!sd) return false;
      if ((sd.metric_deltas || []).length) return true;
      const substantive = (sd.changes || []).filter(c => !/Spine card|inbox audit/i.test(c.text || ""));
      return substantive.length > 0;
    });
    const waitingCount = allItems.filter(item => itemBucket(item) === "waiting").length;

    const sections = [];

    // 1. Lead Summary Banner
    const hero = make("div", null, "brief-hero");
    const heroText = make("div", null, "brief-hero-text");
    const todayStr = new Date().toLocaleDateString(undefined, {weekday: "long", month: "short", day: "numeric"});
    heroText.append(make("p", todayStr, "brief-kicker"));
    const totalActionMins = decisions.reduce((acc, i) => acc + (i.effort_minutes || 2), 0);
    const headlineParts = [];
    if (asks.length) headlineParts.push(plural(asks.length, "live ask"));
    if (decisions.length) headlineParts.push(`${plural(decisions.length, "decision")} ready (~${totalActionMins}m)`);
    if (explore.length) headlineParts.push(plural(explore.length, "prototype or read", "prototypes & reads"));
    if (waitingCount) headlineParts.push(`${waitingCount} waiting on agents`);
    heroText.append(make("h2", headlineParts.join(" · ") || "All clear today"));
    hero.append(heroText);
    if (asks.length + decisions.length > 0) {
      const startBtn = make("button", `Start Quick Triage (${asks.length + decisions.length}) →`, "primary");
      startBtn.type = "button";
      startBtn.onclick = () => { triageScope = "decisions"; setMode("triage"); };
      hero.append(startBtn);
    }
    sections.push(hero);

    // 2. Decisions Ready (lead immediately with actionable calls)
    if (asks.length || decisions.length) {
      const sec = make("section", null, "brief-section");
      sec.append(make("h3", `Decisions ready · ${asks.length + decisions.length}`, "brief-heading"));
      const grid = make("div", null, "brief-grid");
      for (const item of decisions) {
        const card = make("article", null, "brief-card");
        const meta = make("p", null, "brief-card-meta");
        if (DOMAINS[item.domain]) meta.append(DOMAINS[item.domain]);
        const df = deadlineFlag(item.deadline);
        if (df) { if (meta.childNodes.length) meta.append(" · "); meta.append(df); }
        const titleBtn = make("button", item.title, "brief-card-title");
        titleBtn.type = "button";
        titleBtn.onclick = () => openItemInTriage(item, {openSheet: false});
        card.append(meta, titleBtn, makeSpineElement(item));
        const foot = make("div", null, "brief-card-actions");
        const triBtn = make("button", "Triage →", "secondary");
        triBtn.type = "button";
        triBtn.onclick = () => openItemInTriage(item, {openSheet: false});
        foot.append(triBtn);
        if (item.interactive) {
          const appBtn = make("button", "Open interactive ◫", "quiet");
          appBtn.type = "button";
          appBtn.onclick = () => openItemInTriage(item, {openSheet: true});
          foot.append(appBtn);
        }
        card.append(foot);
        grid.append(card);
      }
      sec.append(grid);
      sections.push(sec);
    }

    // 3. Surprisal Diffs ("What moved since last version")
    if (deltas.length) {
      const sec = make("section", null, "brief-section");
      sec.append(make("h3", `Moved since last version · ${deltas.length}`, "brief-heading"));
      const grid = make("div", null, "brief-grid");
      for (const item of deltas.slice(0, 6)) {
        const card = make("article", null, "brief-card");
        const titleBtn = make("button", item.title, "brief-card-title");
        titleBtn.type = "button";
        titleBtn.onclick = () => openItemInTriage(item, {openSheet: false});
        card.append(titleBtn);
        const diffNode = makeSurprisalElement(item);
        if (diffNode) card.append(diffNode);
        grid.append(card);
      }
      sec.append(grid);
      sections.push(sec);
    }

    // 4. Prototypes & Exploratory Findings
    if (explore.length) {
      const sec = make("section", null, "brief-section");
      sec.append(make("h3", `Prototypes & findings · ${explore.length}`, "brief-heading"));
      const grid = make("div", null, "brief-grid");
      for (const item of explore) {
        const card = make("article", null, "brief-card");
        const meta = make("p", null, "brief-card-meta");
        if (DOMAINS[item.domain]) meta.append(DOMAINS[item.domain]);
        if (item.interactive) {
          if (meta.childNodes.length) meta.append(" · ");
          meta.append(flag("Interactive app", "badge-interactive"));
        }
        const titleBtn = make("button", item.title, "brief-card-title");
        titleBtn.type = "button";
        titleBtn.onclick = () => openItemInTriage(item, {openSheet: Boolean(item.interactive)});
        card.append(meta, titleBtn, makeSpineElement(item));
        const foot = make("div", null, "brief-card-actions");
        const inspectBtn = make("button", item.interactive ? "Open interactive ◫" : "Inspect ◫", "quiet");
        inspectBtn.type = "button";
        inspectBtn.onclick = () => openItemInTriage(item, {openSheet: true});
        const absorbBtn = make("button", "Absorb", "quiet");
        absorbBtn.type = "button";
        absorbBtn.onclick = () => (item.kind === "delivery" ? respond(item, "absorb") : triageOperation(item, "absorb"));
        const laterBtn = make("button", "Later", "quiet");
        laterBtn.type = "button";
        laterBtn.onclick = () => (item.kind === "delivery" ? respond(item, "later") : triageOperation(item, "later"));
        foot.append(inspectBtn, absorbBtn, laterBtn);
        card.append(foot);
        grid.append(card);
      }
      sec.append(grid);
      sections.push(sec);
    }

    // 5. Standing Health Pulse Strip
    if (standing.length) {
      const sec = make("section", null, "brief-section brief-standing-strip");
      const alerts = standing.filter(s => ["blocked", "off_track", "at_risk"].includes(s.state) || s.probe?.alert);
      sec.append(make("h3", `Standing monitors · ${standing.length} (${alerts.length ? `${alerts.length} needing attention` : "all healthy"})`, "brief-heading"));
      const pills = make("div", null, "standing-pill-row");
      for (const s of standing) {
        const isAlert = ["blocked", "off_track", "at_risk"].includes(s.state) || s.probe?.alert;
        const a = make("a", null, "standing-pill" + (isAlert ? " is-alert" : ""));
        a.href = itemHref(s);
        a.append(make("span", null, "standing-dot"), s.title);
        pills.append(a);
      }
      sec.append(pills);
      sections.push(sec);
    }

    container.replaceChildren(...sections);
  }

  // --- ALL STREAMS RENDERER ---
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
    fill(details.querySelector(".rows"), sorted, item => unifiedRow(item));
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
    return matches(query, item.title, item.subject, item.summary, item.spine?.what, item.spine?.why, item.spine?.call,
      item.recommended_default, item.category, DOMAINS[item.domain], WORK_TYPES[item.work_type],
      item.origin?.agent, item.origin?.workspace);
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
    const allItems = [
      ...review.deliveries.map(d => ({...d, kind: "delivery"})),
      ...review.operations.map(o => ({...o, kind: "operation"})),
    ];

    const matchingAsks = review.asks.asks.filter(ask => matches(query, ask.title, ask.detail, ask.context, ask.unblocks, ask.project_label, ask.thread_title));
    const {decisionQueue} = computeTriageQueue(allItems, matchingAsks, "");
    const countBadge = element("mode-triage-count");
    countBadge.textContent = String(decisionQueue.length);
    countBadge.hidden = decisionQueue.length === 0;

    // Render active mode
    renderTriageMode(allItems, matchingAsks, query);
    if (currentMode === "brief") {
      renderBriefMode(allItems, matchingAsks, query);
    }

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

      const staffWork = visible.filter(item => item.work_type === "staff_work");
      const explore = visible.filter(item => item.work_type === "prototype" || item.work_type === "exploratory");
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
          : show === "done" ? "Items you accept, absorb, or dismiss are kept here."
          : "";
      }
      fitTitles();
      updateSection();
    }

    searched = query;
    element("review-source").hidden = review.asks.available || (currentMode === "all" && (show === "done" || show === "later" || show === "waiting"));
    element("review-source").replaceChildren(...(review.asks.available ? [] : [make("strong", "Asks unavailable. "), review.asks.reason]));

    const openItems = allItems.filter(item => itemBucket(item) === "open");
    const openDecisions = openItems.filter(item => item.work_type === "staff_work" || hasDecision(item)).length;
    const openExplore = openItems.filter(item => !hasDecision(item) && (item.work_type === "prototype" || item.work_type === "exploratory")).length;
    const waitingTotal = allItems.filter(item => itemBucket(item) === "waiting").length;
    const openStandingAlert = openItems.filter(item => item.work_type === "standing" && ["blocked", "off_track", "at_risk"].includes(item.state)).length;
    const blocking = review.asks.asks.filter(ask => ask.blocking).length;
    element("review-counts").textContent = [
      review.asks.asks.length ? plural(review.asks.asks.length, "ask") + (blocking ? ` (${blocking} blocking)` : "") : null,
      openDecisions ? plural(openDecisions, "decision") + " ready" : null,
      openExplore ? plural(openExplore, "prototype or read", "prototypes & reads") : null,
      waitingTotal ? `${waitingTotal} waiting on agent` : null,
      openStandingAlert ? plural(openStandingAlert, "standing alert") : null,
    ].filter(Boolean).join(" · ") || (review.asks.available ? "Nothing is waiting for you" : "");

    const badgeCount = openDecisions + review.asks.asks.length + openStandingAlert;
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
      absorb: "Marked absorbed.",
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
    const query = element("review-search").value.trim().toLowerCase();
    const allItems = [
      ...review.deliveries.map(d => ({...d, kind: "delivery"})),
      ...review.operations.map(o => ({...o, kind: "operation"})),
    ];
    const matchingAsks = review.asks.asks.filter(ask => matches(query, ask.title, ask.detail, ask.context, ask.unblocks, ask.project_label, ask.thread_title));
    const {decisionQueue, fullOpenQueue} = computeTriageQueue(allItems, matchingAsks, query);
    const queue = triageScope === "all_open" ? fullOpenQueue : decisionQueue;
    if (event.key === "j" || event.key === "ArrowRight") {
      event.preventDefault(); stepTriage(queue, 1);
    } else if (event.key === "k" || event.key === "ArrowLeft") {
      event.preventDefault(); stepTriage(queue, -1);
    } else if (event.key === "i") {
      event.preventDefault(); triageSplitOpen = !triageSplitOpen; render();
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
    if (!document.hidden && !pending.size && !typingTriage && !window.StatusAsks.editing() && !document.querySelector(".triage-snooze[open]")) load();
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
  load().then(updateSection);
  measure({type: "page_open", view: "review"});
})();
