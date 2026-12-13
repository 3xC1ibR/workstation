"use strict";
(() => {
  const element = id => document.getElementById(id);
  const pickers = new Map();
  const make = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  function reviewButton(label, className) {
    const button = make("button", label, className);
    button.type = "button";
    return button;
  }
  const time = value => new Date(value).toLocaleString(undefined, {year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZoneName: "short"});
  function createPicker(select) {
    const wrapper = make("div", null, "picker"), button = make("button", null, "picker-trigger");
    const value = make("span"), options = make("div", null, "picker-options");
    let active = select.selectedIndex, prefix = "", typedAt = 0;
    button.type = "button"; button.id = select.id + "-trigger"; value.id = select.id + "-value";
    options.id = select.id + "-options"; options.hidden = true;
    button.setAttribute("role", "combobox"); button.setAttribute("aria-haspopup", "listbox");
    button.setAttribute("aria-expanded", "false"); button.setAttribute("aria-controls", options.id);
    button.setAttribute("aria-labelledby", select.id + "-label " + value.id);
    for (const attribute of ["aria-required", "aria-describedby"]) {
      if (select.hasAttribute(attribute)) button.setAttribute(attribute, select.getAttribute(attribute));
    }
    options.setAttribute("role", "listbox"); options.setAttribute("aria-labelledby", select.id + "-label");
    element(select.id + "-label").htmlFor = button.id;
    select.before(wrapper); wrapper.append(select, button, options); button.append(value);
    select.classList.add("picker-native"); select.tabIndex = -1; select.setAttribute("aria-hidden", "true");
    function highlight(index, scroll = false) {
      active = Math.max(0, Math.min(index, select.options.length - 1));
      [...options.children].forEach((option, position) => { option.dataset.active = String(position === active); });
      const current = options.children[active];
      if (!options.hidden && current) {
        button.setAttribute("aria-activedescendant", current.id);
        if (scroll) current.scrollIntoView({block: "nearest"});
      }
    }
    function close() {
      options.hidden = true; button.setAttribute("aria-expanded", "false");
      button.removeAttribute("aria-activedescendant"); prefix = "";
    }
    function sync() {
      const highlightedValue = options.children[active]?.dataset.value;
      value.textContent = select.selectedOptions[0]?.textContent || ""; button.title = value.textContent;
      options.replaceChildren();
      [...select.options].forEach((entry, index) => {
        const option = make("div", entry.textContent, "picker-option");
        option.id = select.id + "-option-" + index; option.dataset.value = entry.value;
        option.setAttribute("role", "option"); option.setAttribute("aria-selected", String(entry.selected));
        option.addEventListener("pointermove", () => highlight(index));
        option.addEventListener("mousedown", event => event.preventDefault());
        option.onclick = () => choose(index); options.append(option);
      });
      const preserved = [...select.options].findIndex(entry => entry.value === highlightedValue);
      highlight(!options.hidden && preserved >= 0 ? preserved : select.selectedIndex);
    }
    function open() {
      for (const picker of pickers.values()) picker.close();
      button.focus({preventScroll: true});
      options.hidden = false; button.setAttribute("aria-expanded", "true"); highlight(select.selectedIndex, true);
    }
    function choose(index) {
      select.selectedIndex = index; close(); sync();
      select.dispatchEvent(new Event("input", {bubbles: true})); button.focus({preventScroll: true});
    }
    button.onclick = () => options.hidden ? open() : close();
    button.onkeydown = event => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      if (event.key === "Tab") { close(); return; }
      if (event.key === "Escape") { if (!options.hidden) event.preventDefault(); close(); return; }
      if (["Enter", " ", "ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
        event.preventDefault();
        const wasClosed = options.hidden;
        if (wasClosed) open();
        if (event.key === "Home") highlight(0, true);
        else if (event.key === "End") highlight(select.options.length - 1, true);
        else if (!wasClosed && (event.key === "Enter" || event.key === " ")) choose(active);
        else if (!wasClosed) highlight(active + (event.key === "ArrowDown" ? 1 : -1), true);
      } else if (event.key.length === 1) {
        event.preventDefault(); if (options.hidden) open();
        const now = Date.now(); prefix = now - typedAt > 700 ? event.key : prefix + event.key; typedAt = now;
        const query = [...prefix].every(letter => letter === prefix[0]) ? prefix[0] : prefix;
        for (let offset = 1; offset <= select.options.length; offset++) {
          const index = (active + offset) % select.options.length;
          if (select.options[index].textContent.toLowerCase().startsWith(query.toLowerCase())) { highlight(index, true); break; }
        }
      }
    };
    button.addEventListener("blur", close);
    document.addEventListener("pointerdown", event => { if (!wrapper.contains(event.target)) close(); });
    select.addEventListener("input", sync); sync();
    return {sync, close};
  }
  // Age as a person would say it: relative within a day, then the calendar date. The exact time stays in the title.
  function elapsed(value, now = Date.now()) {
    const seconds = Math.max(0, (now - new Date(value).getTime()) / 1000), date = new Date(value);
    if (seconds < 90) return "now";
    if (seconds < 3600) return `${Math.round(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.round(seconds / 3600)}h ago`;
    return date.toLocaleDateString(undefined, {month: "short", day: "numeric",
      ...(date.getFullYear() === new Date(now).getFullYear() ? {} : {year: "numeric"})});
  }
  // Shared review grammar: state, kind/domain, then effort. Ask source follows inline.
  function createReviewMetadata(item, {ask = false, outcome = null} = {}) {
    const line = make("span", null, "metadata-tokens");
    const due = item.deadline || item.due_at;
    const dueTime = Date.parse(due);
    let state = null;
    if (outcome) state = outcome;
    else if (ask && item.blocking) state = make("span", "Blocking", "flag-blocking");
    else if (item.overdue || dueTime < Date.now()) state = make("span", "Overdue", "flag-attention");
    else if (dueTime - Date.now() <= 7 * 86400e3) state = make("span", "Due " + shortDate(due), "flag-attention");
    else if (item.state === "at_risk") state = make("span", "At risk", "flag-attention");
    else if (ask && (item.thread_closed || item.stale)) state = make("span", item.thread_closed ? "Thread closed" : "Agent inactive", "tone-quiet");
    const askKind = item.ask_kind || item.kind;
    const kind = ask ? (askKind ? askKind[0].toUpperCase() + askKind.slice(1) : "Request") : DOMAINS[item.domain];
    const minutes = ask ? item.effort_minutes : item.total_minutes;
    const parts = [state, kind, minutes ? `~${minutes} min` : null].filter(Boolean);
    if (!ask && item.interactive) parts.push("Interactive");
    // The space before a separator does not break, so a wrapped line never begins with the dot.
    parts.forEach((part, index) => { if (index) line.append("\u00a0· "); line.append(part); });
    return line;
  }
  // Format author-written inline code without interpreting markup or changing the words.
  function inlineText(tag, text, className, stripUnmatched = true) {
    const node = make(tag, null, className);
    for (const part of String(text || "").split(/(`[^`]+`)/)) {
      node.append(part.startsWith("`") && part.endsWith("`")
        ? make("code", part.slice(1, -1)) : stripUnmatched ? part.replace(/`/g, "") : part);
    }
    return node;
  }
  function appendReviewContext(line, value, source = "") {
    const inlineAge = reviewAge(value, source);
    if (inlineAge) {
      const age = make("span", null, "row-age"); age.append("\u00a0· ", inlineAge); line.append(age);
    }
    if (source) { line.append(make("span", "\u00a0· ", "metadata-separator"), inlineText("span", source, "metadata-source")); }
    line.title = line.textContent.replace(/\u00a0/g, " ");
    line.setAttribute("aria-label", line.title);
  }
  function reviewAge(value, source = "") {
    const age = elapsed(value);
    // Only calendar ages can duplicate the trailing calendar date in an author's source context.
    if (!/ago$|^now$/.test(age)) {
      const iso = source.match(/(\d{4}-\d{2}-\d{2})[)\s]*$/);
      const named = source.match(/((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}(?:,?\s+\d{4})?)[)\s]*$/i);
      const trailing = iso ? iso[1] : named ? named[1] : null;
      if (trailing) {
        const date = new Date(iso ? trailing + "T12:00:00" : /\d{4}/.test(trailing) ? trailing : trailing + " " + new Date(value).getFullYear());
        const original = new Date(value);
        if (date.getFullYear() === original.getFullYear() && date.getMonth() === original.getMonth() && date.getDate() === original.getDate()) return null;
      }
    }
    const node = make("time", age); node.dateTime = value; node.title = time(value); return node;
  }
  function pathTitle(node, title) {
    for (const token of String(title).split(/(\S*[\/_]\S*)/)) {
      if (!/[\/_]/.test(token)) { node.append(token); continue; }
      const path = make("span", null, "path-token");
      token.split(/(?<=[\/_])/).forEach(part => { path.append(make("span", part, "path-component")); if (/[\/_]$/.test(part)) path.append(make("wbr")); });
      node.append(path);
    }
    return node;
  }
  // A list title is set without its closing full stop; question marks and ellipses stay.
  const listTitle = text => String(text);
  // The way to the agent's conversation. It opens Ribbon Field and records nothing as a response.
  function conversationLink(href) {
    const link = make("a", "Conversation ↗", "quiet-link"); link.href = href;
    link.setAttribute("aria-label", "Open the agent's conversation in Ribbon Field");
    return link;
  }
  // A web address as link text: it may break after a slash, never inside a word.
  function addressText(link, address) {
    const [, scheme, rest] = address.match(/^([a-z]+:\/\/)?(.*)$/i);
    rest.split("/").forEach((piece, index, pieces) => { link.append((index ? "" : scheme || "") + piece + (index < pieces.length - 1 ? "/" : "")); if (index < pieces.length - 1) link.append(document.createElement("wbr")); });
    return link;
  }
  // A title too long for its lines ends at a whole word, never inside a figure; the full title stays in its tooltip and name.
  function fitTitles(root = document) {
    for (const node of root.querySelectorAll(".row-title")) {
      const full = node.dataset.full || node.textContent, named = node.closest("a, button");
      node.dataset.full = full; node.textContent = full; node.removeAttribute("title");
      if (named && named.dataset.fitted) { named.removeAttribute("aria-label"); delete named.dataset.fitted; }
      if (node.closest(".ask")) {
        node.replaceChildren(); pathTitle(node, full);
        continue; // Whole ask titles wrap paths at component boundaries.
      }
      node.title = full;
      if (node.scrollHeight <= node.clientHeight + 1) continue;
      const words = full.split(" "); let low = 1, high = words.length - 1;
      const cut = count => words.slice(0, count).join(" ").replace(/[\s,;:.(\-–—]+$/, "") + "…";
      while (low < high) {
        const middle = Math.ceil((low + high) / 2); node.textContent = cut(middle);
        if (node.scrollHeight <= node.clientHeight + 1) low = middle; else high = middle - 1;
      }
      node.textContent = cut(low); node.title = full;
      if (named && !named.hasAttribute("aria-label")) { named.setAttribute("aria-label", full); named.dataset.fitted = "true"; }
    }
  }
  let fitting = 0;
  addEventListener("resize", () => { cancelAnimationFrame(fitting); fitting = requestAnimationFrame(() => fitTitles()); });
  // Choices as rows: one is chosen, then sent with the panel's solid button. Choosing the chosen row again clears it.
  // `choices` holds {value, label, tag}; `change(value)` receives the chosen value, or null when cleared.
  function createChoices(name, label, choices, chosen, disabled, change) {
    const group = make("div", null, "choices"); group.setAttribute("role", "radiogroup"); group.setAttribute("aria-label", label);
    for (const choice of choices) {
      // A choice may separate its name from its rationale: `title` is compared at a glance, `detail` is read in full.
      const row = make("label", null, "choice"), input = make("input"), text = make("span", choice.title || choice.label, "choice-text");
      input.type = "radio"; input.name = name; input.value = choice.value; input.checked = choice.value === chosen; input.disabled = disabled;
      input.setAttribute("aria-label", choice.label);
      input.onclick = () => { if (chosen === choice.value) { input.checked = false; chosen = null; } else chosen = choice.value; change(chosen); };
      row.append(input, make("span", null, "choice-mark"), text);
      if (choice.tag) row.append(make("span", choice.tag, "choice-tag"));
      if (choice.title && choice.detail) {
        // A narrow sheet lists option names for comparison and opens each rationale on request; a wide one shows them all.
        const detail = make("span", choice.detail, "choice-detail"), disclosure = make("button", "Details", "choice-disclosure");
        detail.id = `${name}-detail-${group.children.length}`; detail.dataset.open = "false";
        disclosure.type = "button"; disclosure.setAttribute("aria-expanded", "false"); disclosure.setAttribute("aria-controls", detail.id);
        disclosure.setAttribute("aria-label", `Details: ${choice.title}`); disclosure.append(createChevron());
        disclosure.onclick = event => {
          event.preventDefault(); event.stopPropagation();
          const open = detail.dataset.open !== "true";
          detail.dataset.open = String(open); disclosure.setAttribute("aria-expanded", String(open));
        };
        row.append(disclosure, detail);
      }
      group.append(row);
    }
    return group;
  }
  // A single line for words that grows with what is written.
  function createLine(className, value, placeholder, label, limit, input) {
    const field = make("textarea", null, className + " line-field"); field.rows = 1; field.maxLength = limit; field.value = value;
    field.placeholder = placeholder; field.setAttribute("aria-label", label);
    const fit = () => { if (!CSS.supports("field-sizing", "content")) { field.style.height = "auto"; field.style.height = field.scrollHeight + field.offsetHeight - field.clientHeight + "px"; } };
    field.oninput = () => { input(field.value); fit(); };
    queueMicrotask(fit);
    return field;
  }
  // Requests to the Status service that served this page. Portable reports do not use these.
  const base = document.documentElement.dataset.base || "";
  let token;
  async function request(path, body, {keepalive = false} = {}) {
    let response;
    try {
      if (body !== undefined && !token) token = (await request("/api/config")).token;
      response = await fetch(base + path, {cache: "no-store", keepalive, ...(body === undefined ? {} : {
        method: "POST", headers: {"Content-Type": "application/json", "X-Status-Token": token}, body: JSON.stringify(body)
      })});
    } catch (failure) {
      if (failure.status) throw failure;
      throw Error("Could not reach the Status service. Check the connection and try again.");
    }
    const result = await response.json().catch(() => ({}));
    if (response.status === 403 && body !== undefined) token = undefined;      // the service restarted; fetch a new token next time
    if (!response.ok) throw Object.assign(Error(result.error || "The Status service could not complete this request."), {status: response.status});
    return result;
  }
  // Content-free usage measurement; a failed measurement never interrupts the page.
  const measure = fields => request("/api/events", {...fields, narrow: matchMedia("(max-width: 640px)").matches}).catch(() => {});
  // A moment in the reader's own timezone: the year appears only when it is not this one, and the full form stays in the title.
  const moment = value => { const date = new Date(value); return date.toLocaleString(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
    ...(date.getFullYear() === new Date().getFullYear() ? {} : {year: "numeric"})}); };
  const localizeTimes = (root = document) => {
    for (const node of root.querySelectorAll("time[datetime]")) { node.textContent = moment(node.dateTime); node.title = time(node.dateTime); }
  };
  // Where an address leads from this page, so that everything on this host stays in this tab. `publicUrl` is the
  // review page's address on the shared host, when one is configured; `item` is the report or delivery to return to.
  // Result: {kind, href}. "page" is a page of the review page under the address in use; "application" is another
  // application on the shared host, shown framed by /embedded; "website" is any other host; "ribbon-field" is an
  // agentcoord:// link. null means the address is none of these and must not be opened on a document's request.
  const PAGE_ROUTE = /^\/(?:(?:reports|operations)\/[a-f0-9]{64}|deliveries\/[a-f0-9]{64}(?:\/attachments\/[0-9]{1,2})?)?$/;
  const APPLICATION_ADDRESS = /^(?:\/[A-Za-z0-9._~-]+)+\/?$/;
  function destination(href, publicUrl, item) {
    if (typeof href !== "string" || !href || href.length > 2000) return null;
    if (/^agentcoord:\/\/[^\s]+$/.test(href)) return {kind: "ribbon-field", href};
    if (!/^(?:https?:\/\/|\/(?!\/))/.test(href)) return null;                           // javascript:, data:, and every other scheme
    let target, shared = null;
    try { target = new URL(href, location.origin); if (publicUrl) shared = new URL(publicUrl); } catch { return null; }
    if (target.username || target.password) return null;
    const onSharedHost = Boolean(shared) && target.origin === shared.origin;
    if (!onSharedHost && target.origin !== location.origin) return {kind: "website", href: target.href};
    const prefix = shared ? shared.pathname.replace(/\/$/, "") : "", path = target.pathname;
    const page = route => PAGE_ROUTE.test(route) && !target.search ? {kind: "page", href: base + route + target.hash} : null;
    const within = path === prefix || path.startsWith(prefix + "/");
    if (!onSharedHost) {                                                                // this machine's own address: every path is the review page's
      if (PAGE_ROUTE.test(path) || !shared || !prefix || within) return page(path);
    } else if (!prefix || within) return page(path.slice(prefix.length) || "/");        // the review page on the shared host
    else if (path !== "/" && PAGE_ROUTE.test(path)) return page(path);                   // a page route written without the prefix
    if (target.search || target.hash || !APPLICATION_ADDRESS.test(path)) return null;
    return {kind: "application", href: `${base}/embedded?address=${path}` + (item ? `&from=${item}` : "")};
  }
  const DOMAINS = {income: "Income", infra: "Infra", research: "Research", learning: "Learning", life: "Life", meta: "Meta"};

  // --- Responses: one vocabulary and one set of rules for every report and delivery, wherever it is shown. ---
  // Approve, Done and Reply are sent to the agent's conversation. Not now, Close, Save and the ratings are not.
  const RECOMMENDED = "recommended_default";
  const CLOSE_REASONS = [["noted", "Noted"], ["handled", "Already handled"], ["unwanted", "Don't want this"], ["obsolete", "No longer relevant"]];
  const CLOSE_WORDS = Object.fromEntries(CLOSE_REASONS);
  const closeAction = reason => reason === "unwanted" ? "dismiss" : "absorb";
  const responsePath = kind => kind === "delivery" ? "/api/delivery-response" : "/api/operation-triage";

  // What an item offers to approve, from either kind of record: [{value, label, rawLabel, title, detail, tag}].
  function choicesFor(item) {
    if (item.kind === "delivery") {
      const options = item.decision?.options || [];
      return [
        ...(item.recommended_default ? [{value: RECOMMENDED, label: item.recommended_default, rawLabel: item.recommended_default, tag: "Recommended"}] : []),
        ...options.map(option => ({value: option, label: option, rawLabel: option})),
      ];
    }
    const decision = item.primary_decision;
    if (!decision) return [];
    const options = decision.options || [];
    if (!options.length) return decision.recommendation ? [{value: RECOMMENDED, label: decision.recommendation, rawLabel: decision.recommendation, tag: "Recommended"}] : [];
    const list = options.map(option => ({
      value: option.recommended ? RECOMMENDED : option.label,
      label: option.label + (option.summary ? ` — ${option.summary}` : ""),
      title: option.label, detail: option.summary || undefined, rawLabel: option.label,
      tag: option.recommended ? "Recommended" : undefined,
    }));
    if (!options.some(option => option.recommended) && decision.recommendation) {
      list.unshift({value: RECOMMENDED, label: decision.recommendation, rawLabel: decision.recommendation, tag: "Recommended"});
    }
    return list;
  }

  // What the page needs to respond to one item and to tell its agent: the same record for a row, a sheet or a page.
  // `item` is a review-list record with `kind` "delivery" or "operation".
  function responseTarget(item) {
    const delivery = item.kind === "delivery";
    const thread = typeof item.thread === "string" && item.thread.match(/^agentcoord:\/\/thread\/([A-Za-z0-9_-]{1,128})$/);
    const session = delivery ? (thread ? thread[1] : item.origin?.thread_id || null)
      : item.origin?.thread_id || (item.threads?.length ? item.threads[item.threads.length - 1] : null);
    const number = delivery ? item.number : item.version_count;
    return {
      kind: delivery ? "delivery" : "report", id: delivery ? item.id : item.latest, session,
      agent: item.origin?.agent || null,
      label: `${delivery ? "your delivery" : "your report"} "${item.title}"` + (number > 1 ? ` (version ${number})` : ""),
      question: delivery ? item.decision?.question || null : item.primary_decision?.question || null,
      needs: item.ask?.needs || [], choices: choicesFor(item), plans: Boolean(item.plan_summary),
    };
  }

  // The words the agent receives. They say what he did, on what, and what the agent should do next.
  function agentMessage(target, response, planChanges = []) {
    const lines = [];
    // His edits to the change plan travel with the response they belong to, in the plan's own words.
    const plan = planChanges.length ? ["", "Plan changes he made on the page:", ...planChanges.map(line => `- ${line}`)] : [];
    if (response.type === "accepted") {
      const chosen = target.choices.find(choice => choice.value === response.choice || choice.rawLabel === response.choice);
      lines.push(`Approved on the Status review page: ${target.label}.`, "");
      if (target.question) lines.push(`Question: ${target.question}`);
      lines.push(`Approved: ${chosen?.rawLabel || response.choice}`);
      if (response.note) lines.push(`Note: ${response.note}`);
      lines.push(...plan);
      lines.push("", "Go ahead now. Publish a new version when it is done, or sooner if something has to change first.");
    } else if (response.type === "absorbed") {
      lines.push(`Marked done on the Status review page: ${target.label}.`, "");
      for (const action of target.needs) lines.push(`Done: ${action}`);
      if (response.note) lines.push(`Note: ${response.note}`);
      lines.push(...plan);
      lines.push("", "Continue from here. Publish a new version if you need anything else from the user.");
    } else {
      lines.push(`Reply from the Status review page on ${target.label}:`, "", response.note || "", ...plan, "",
        "The item now waits for you. Publish a new version that answers this, or finish your thread if nothing more is needed.");
    }
    return lines.join("\n");
  }

  // The message for a response, with the plan edits as saved now: he may have edited them in the full report a moment ago.
  async function composeMessage(target, response) {
    const planChanges = target.plans
      ? await request(`/api/plan-edits/${target.kind}/${target.id}`).then(result => result.summary || [], () => [])
      : [];
    return agentMessage(target, response, planChanges);
  }

  // Deliver a response that is already recorded but never reached the agent, and record that it arrived.
  // On this Mac the Status service forwards the message; another device sends through its own Ribbon Field pairing.
  async function tellAgent(target, response) {
    if (!target.session) throw Error("No conversation is linked to this item.");
    const message = await composeMessage(target, response);
    const rf = window.StatusAsks?.ribbonField;
    if (rf) await rf.connect();
    if (!rf || rf.local) await request("/api/item-message", {kind: target.kind, id: target.id, message});
    else await rf.queueMessage(target.session, {message, requestId: "review-page-response-" + crypto.randomUUID()});
    return request("/api/response-receipt", {kind: target.kind, id: target.id});
  }

  // Record a response. Approve, Done and Reply on an item with a conversation are sent to the agent FIRST and recorded
  // only once they arrived, so a response the agent never got is never shown as given: if sending fails this throws,
  // nothing is recorded, and the item stays open with his choice and note.
  // Resolves {record, told}: `told` is true when the agent's conversation has the message, null when the response is
  // not one that is sent (or no conversation is linked; then `reason` says so).
  async function respondToItem(target, action, options) {
    const recordReading = action === "reopen" ? null : window.StatusReading?.stage(target.kind, target.id);
    const result = await submitItemResponse(target, action, options);
    recordReading?.();
    return result;
  }

  async function submitItemResponse(target, action, {choice, note, until, reason, tell = false} = {}) {
    const fields = {
      id: target.id, action,
      ...(choice ? {choice} : {}), ...(note ? {note} : {}), ...(until ? {snooze_until: until} : {}), ...(reason ? {reason} : {}),
    };
    const sent = action === "accept" || action === "hold" || (action === "absorb" && tell);
    if (!sent) return {record: await request(responsePath(target.kind), fields), told: null};
    if (!target.session) {
      return {record: await request(responsePath(target.kind), fields), told: null, reason: "No conversation is linked to this item."};
    }
    const type = {accept: "accepted", hold: "waiting", absorb: "absorbed"}[action];
    const message = await composeMessage(target, {type, choice: action === "accept" ? choice || RECOMMENDED : null, note});
    const rf = window.StatusAsks?.ribbonField;
    const connection = rf ? await rf.connect() : null;
    if (!rf || rf.local) {
      // The service sends it over this Mac's loopback interface and writes the response only if it arrived.
      return {record: await request(responsePath(target.kind), {...fields, message}), told: true};
    }
    // Another device: send through this browser's Ribbon Field pairing, then record the response with its receipt.
    if (connection?.state !== "ready") {
      throw Error(connection?.state === "unpaired"
        ? "This browser isn't paired with Ribbon Field, so this can't reach the agent and nothing was recorded. Pair it from Remote access in Ribbon Field on your Mac, or respond there."
        : "Ribbon Field can't be reached from this page, so this can't reach the agent and nothing was recorded. Respond on your Mac.");
    }
    const requestId = "review-page-response-" + crypto.randomUUID();
    await rf.queueMessage(target.session, {message, requestId});
    // One write records the response with its receipt; the service refuses an Approve or Reply that names neither.
    return {record: await request(responsePath(target.kind), {...fields, sent_request: requestId}), told: true};
  }

  const markItem = (target, marks) => request("/api/item-mark", {kind: target.kind, id: target.id, ...marks});

  // One sentence that says which controls reach the agent, so no one has to guess what a button wakes.
  // `primary` is the word on the solid button, "Approve" or "Done", when the item has one.
  function responseCaption(target, {asks, primary = null}) {
    const who = target.agent || "the agent";
    if (!target.session) return `No conversation is linked to this item, so ${who} sees your response the next time it checks.`;
    if (!asks) return `Reply goes to ${who} now. Like, Dislike and Save notify no one.`;
    return `${primary ? primary + " and Reply go" : "Reply goes"} to ${who} now. Not now and Close notify no one.`;
  }

  // What he already did with an item, in the page's words: {label, tone, detail}.
  function responseStatus(item) {
    const response = item.kind === "delivery" ? item.response : item.triage;
    if (item.withdrawn) return {label: "Withdrawn by the agent", tone: "quiet", detail: item.withdrawn.reason || ""};
    if (!response) return null;
    // Only a delivery this page made is claimed. An agent may also have read an unsent response on its own check.
    // `response_unsent` marks an Approve or Reply recorded since the service sends first that still has no receipt.
    const told = response.notified_at ? "Sent to the agent" : item.response_unsent ? "Not sent to the agent" : null;
    if (response.type === "accepted") return {label: "Approved", tone: "positive", detail: told || "", told: Boolean(response.notified_at)};
    if (response.type === "answered") return {label: "Answered", tone: "positive", detail: told || ""};
    if (response.type === "waiting") return {label: response.notified_at ? "With the agent" : "Reply recorded", tone: "quiet", detail: told || "", told: Boolean(response.notified_at)};
    if (response.type === "snoozed") return {label: `Not now until ${shortDate(response.snooze_until)}`, tone: "quiet", detail: ""};
    if (response.type === "later") return {label: "Saved", tone: "quiet", detail: ""};
    const reason = CLOSE_WORDS[response.reason] || (response.type === "dismissed" ? CLOSE_WORDS.unwanted : "");
    return {label: "Closed", tone: response.type === "dismissed" ? "dismissed" : "quiet", detail: [reason, response.reason === "handled" && told ? told : ""].filter(Boolean).join(" · ")};
  }
  const shortDate = value => {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return "";
    return date.toLocaleDateString(undefined, {month: "short", day: "numeric",
      ...(date.getFullYear() === new Date().getFullYear() ? {} : {year: "numeric"})});
  };
  function localNineAM(daysAhead) {
    const target = new Date();
    target.setHours(9, 0, 0, 0);
    target.setDate(target.getDate() + daysAhead);
    return target.toISOString();
  }
  function snoozePresets() {
    const today = new Date().getDay();                 // 0 = Sun, 6 = Sat
    const untilWeekend = today === 6 ? 7 : (6 - today);
    const untilMonday = today === 1 ? 7 : ((8 - today) % 7 || 7);
    return [
      {label: "Tomorrow", until: localNineAM(1)},
      {label: "This weekend", until: localNineAM(untilWeekend)},
      {label: "Next week", until: localNineAM(untilMonday)},
    ];
  }
  function createChevron() {
    const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    icon.setAttribute("viewBox", "0 0 12 12"); icon.setAttribute("aria-hidden", "true");
    icon.classList.add("control-chevron");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M3 4.5 6 7.5 9 4.5"); icon.append(path); return icon;
  }
  // A quiet menu that opens above its word: the shape shared by Not now and Close.
  function createMenu(label, description, note) {
    const menu = make("details", null, "ask-snooze triage-snooze");
    const summary = make("summary", label);
    summary.setAttribute("aria-label", description); summary.append(createChevron());
    const choices = make("div", null, "ask-snooze-choices");
    if (note) choices.append(make("p", note, "menu-note"));
    menu.append(summary, choices);
    menu.addEventListener("toggle", () => {
      if (!menu.open) return;
      for (const other of document.querySelectorAll(".triage-snooze[open]")) if (other !== menu) other.open = false;
    });
    return {menu, choices};
  }
  // Not now: hidden until a date he picks. It returns then, or sooner when the agent asks something new.
  function createNotNow(onChoose, disabled = false) {
    const {menu, choices} = createMenu("Not now", "Not now: hide until a date", "Comes back on the date, or sooner if the ask changes.");
    menu.dataset.menu = "not-now";
    for (const preset of snoozePresets()) {
      const button = make("button", preset.label, "quiet");
      button.type = "button";
      button.disabled = disabled;
      button.onclick = event => { event.stopPropagation(); menu.open = false; onChoose(preset.until); };
      choices.append(button);
    }
    const custom = make("div", null, "snooze-custom");
    const picker = make("input", null, "snooze-date");
    picker.type = "date";
    picker.disabled = disabled;
    const minDate = new Date(); minDate.setDate(minDate.getDate() + 1);
    picker.min = `${minDate.getFullYear()}-${String(minDate.getMonth() + 1).padStart(2, "0")}-${String(minDate.getDate()).padStart(2, "0")}`;
    picker.value = picker.min;
    picker.setAttribute("aria-label", "Not now until date");
    const apply = make("button", "Set", "quiet");
    apply.type = "button";
    apply.disabled = disabled;
    apply.onclick = event => {
      event.stopPropagation();
      if (!picker.value) return;
      const [year, month, day] = picker.value.split("-").map(Number);
      const chosen = new Date(year, month - 1, day, 9, 0, 0, 0);
      menu.open = false;
      onChoose(chosen.toISOString());
    };
    custom.append(picker, apply);
    choices.append(custom);
    return menu;
  }
  // Close: finished with this item, and why. The reason is what a report writer learns from.
  function createClose(onChoose, disabled = false) {
    const {menu, choices} = createMenu("Close", "Close, with a reason", "Nothing is sent to the agent.");
    menu.dataset.menu = "close";
    for (const [reason, label] of CLOSE_REASONS) {
      const button = make("button", label, "quiet");
      button.type = "button"; button.disabled = disabled; button.dataset.reason = reason;
      button.onclick = event => { event.stopPropagation(); menu.open = false; onChoose(reason); };
      choices.append(button);
    }
    return menu;
  }
  // Like, Dislike and Save: marks for report writers and for his own shelf. They never move an item.
  function createMarks(item, change, disabled = false) {
    const group = make("div", null, "item-marks");
    const toggle = (label, pressed, description, handler) => {
      const button = make("button", label, "quiet mark-toggle");
      button.type = "button"; button.disabled = disabled;
      button.setAttribute("aria-pressed", String(pressed)); button.title = description;
      button.onclick = event => { event.stopPropagation(); handler(); };
      group.append(button);
    };
    const rating = item.rating?.value;
    toggle("Like", rating === "liked", "More reports like this one", () => change({rating: rating === "liked" ? "none" : "liked"}));
    toggle("Dislike", rating === "disliked", "Fewer reports like this one", () => change({rating: rating === "disliked" ? "none" : "disliked"}));
    toggle(item.saved_at ? "Saved" : "Save", Boolean(item.saved_at), "Keep this in Saved to come back to", () => change({saved: !item.saved_at}));
    return group;
  }
  const REVERSIBILITY_WORDS = {reversible: "Reversible", costly: "Costly to reverse", irreversible: "Irreversible"};
  const CONFIDENCE_WORDS = {high: "High confidence", moderate: "Moderate confidence", low: "Low confidence"};

  // The response to one open item, built the same way wherever the item is shown: what is asked, the choices, one
  // note field, the sentence that says what reaches the agent, and the controls.
  //   item    a review-list record with `kind` "delivery" or "operation"
  //   state   {note, chosen}, kept by the caller so that a redraw loses nothing he typed
  //   send    (action, {choice, note, until, reason, tell}) => Promise<boolean>: record one response
  //   mark    ({rating, saved, note}) => Promise: record a like, a dislike or a save
  //   next    optional () => void: the solid button of an item that asks nothing, where another item follows
  //   stated  true where the page around the panel already states the question, its risk and what needs him
  // Returns {panel, commit, utility, note}: the panel, its strip of controls, the quiet row within it, the note field.
  function createResponsePanel(item, {state, disabled = false, send, mark, next, heading = "h3", stated = false}) {
    const panel = make("section", null, "triage-action-panel");
    const target = responseTarget(item), asks = Boolean(item.asks);
    const decision = item.kind === "operation" ? item.primary_decision : null;
    const choices = asks ? target.choices : [], needs = asks ? target.needs : [];
    if (asks && !stated) {
      if (target.question) panel.append(make(heading, target.question, "decision-question"));
      const risk = [REVERSIBILITY_WORDS[item.kind === "delivery" ? item.reversibility : decision?.reversibility],
                    CONFIDENCE_WORDS[item.kind === "delivery" ? item.confidence : decision?.confidence]].filter(Boolean);
      if (risk.length) panel.append(make("p", risk.join(" · "), "decision-meta"));
    }
    // The recommendation starts chosen. Without one nothing is chosen, so Approve never approves an arbitrary option.
    if (choices.length && state.chosen === undefined) state.chosen = choices.find(choice => choice.value === RECOMMENDED)?.value ?? null;
    let approve = null, reply = null;
    const draft = () => (state.note || "").trim();
    // Known before he presses anything: a response that cannot reach the agent is not offered as if it could.
    const rf = window.StatusAsks?.ribbonField;
    const rfState = rf?.state;
    const unreachable = Boolean(target.session && rf?.unreachable);
    let unpaired = Boolean(target.session && rfState === "unpaired");
    const elsewhere = Boolean(target.session && rfState === "elsewhere");
    const sync = () => {
      const blocked = unreachable || unpaired || elsewhere;
      if (approve) approve.disabled = disabled || blocked || (choices.length > 0 && !state.chosen);
      if (reply) reply.disabled = disabled || blocked;            // with nothing written, Reply moves to the field
    };
    if (choices.length) {
      panel.append(createChoices(`response-choice-${target.id.slice(0, 12)}`, "Decision options", choices, state.chosen, disabled, value => { state.chosen = value; sync(); }));
    }
    if (asks && !stated && needs.length) {
      // The actions are labelled and follow the choices, so that Done, or the second thing asked beside a question,
      // is never a bare list between the question and its options.
      const list = make("ul", null, "needs-list"); list.setAttribute("aria-label", "Needs you");
      for (const action of needs) list.append(inlineText("li", action, null, false));
      panel.append(make("p", choices.length ? "Also needs you" : "Needs you", "margin-label"), list);
    }
    const placeholder = !asks ? "Reply to the agent, or say why you like or dislike this"
      : choices.length || needs.length ? "Add a note for the agent, or write a reply" : "Write your answer";
    const note = createLine("response-note", state.note || "", placeholder, "Note or reply for the agent", 4000, text => { state.note = text; sync(); });
    note.disabled = disabled;
    const commit = make("div", null, "triage-commit"), buttons = make("div", null, "triage-primary-buttons"), utility = make("div", null, "triage-utility-buttons");
    note.addEventListener("keydown", event => {
      const solid = buttons.querySelector("button.primary");
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && solid && !solid.disabled) { event.preventDefault(); solid.click(); }
    });
    const composer = make("div", null, "ask-composer");
    composer.append(note);
    panel.append(composer, make("p", responseCaption(target, {asks, primary: choices.length ? "Approve" : needs.length ? "Done" : null}), "response-caption"));
    if (unreachable) {
      const words = choices.length ? "Approve and Reply" : needs.length ? "Done and Reply" : "Reply";
      const notice = make("p", `Ribbon Field isn't answering on this Mac, so ${words} can't reach ${target.agent || "the agent"}. Open Ribbon Field, then reload this page.${asks ? " Not now and Close still work." : ""}`, "failure");
      notice.setAttribute("role", "status");
      panel.append(notice);
    } else if (unpaired && rf?.createPairingForm) {
      // Pairing enables Approve, Done and Reply where they stand. The note, the choice and the sheet stay as they are.
      const pairing = rf.createPairingForm(() => { unpaired = false; pairing.remove(); sync(); });
      panel.append(pairing);
    } else if (elsewhere) {
      const words = choices.length ? "Approve and Reply" : needs.length ? "Done and Reply" : "Reply";
      const notice = make("p", `Ribbon Field can't be reached from this address, so ${words} are unavailable here.${asks ? " Not now and Close still work." : ""}`, "failure");
      notice.setAttribute("role", "status");
      panel.append(notice);
    }

    // The words in the note field go with whichever control he presses next.
    const respond = async (action, extra = {}) => {
      if (await send(action, {...extra, note: draft() || undefined})) { state.note = ""; state.chosen = undefined; }
    };
    const button = (label, className, handler) => {
      const node = make("button", label, className);
      node.type = "button"; node.disabled = disabled; node.onclick = handler;
      buttons.append(node);
      return node;
    };
    if (choices.length) {
      approve = button("Approve", "primary", () => {
        const matched = choices.find(choice => choice.value === state.chosen);
        respond("accept", {choice: state.chosen === RECOMMENDED ? RECOMMENDED : matched?.rawLabel || state.chosen});
      });
    } else if (needs.length) {
      approve = button("Done", "primary", () => respond("absorb", {reason: "handled", tell: true}));
    } else if (!asks && next) {
      button("Next", "primary", next);
    }
    // A reply is the solid button only where it is the answer: an ask with no choices and nothing to mark done.
    reply = button("Reply", asks && !buttons.childNodes.length ? "primary" : "secondary", () => {
      if (!draft()) { note.focus(); return; }
      respond("hold");
    });
    sync();
    const close = () => createClose(reason => respond(closeAction(reason), {reason}), disabled);
    if (asks) utility.append(createNotNow(until => respond("snooze", {until}), disabled), close());
    else {
      utility.append(createMarks(item, marks => {
        const reason = marks.rating && marks.rating !== "none" ? draft() : "";
        return Promise.resolve(mark({...marks, ...(reason ? {note: reason} : {})})).then(() => { if (reason) state.note = ""; });
      }, disabled));
      if (item.place === "ongoing" || item.withheld) utility.append(close());
    }
    commit.append(buttons, utility);
    panel.append(commit);
    return {panel, commit, utility, note};
  }

  // What stands on an item he has already responded to, or that its agent withdrew, with the way back.
  //   send    as for createResponsePanel; "reopen" clears the response
  //   resend  optional () => Promise: deliver a recorded approval or reply that did not reach the agent
  function createResponseOutcome(item, {disabled = false, send, resend}) {
    const status = responseStatus(item), response = item.kind === "delivery" ? item.response : item.triage;
    const outcome = make("div", null, "response-outcome"), line = make("p", null, "response-status"), quiet = make("div", null, "response-quiet");
    line.append(make("span", status.label, status.tone === "positive" ? "outcome-accepted" : status.tone === "dismissed" ? "outcome-dismissed" : "outcome-quiet"));
    if (status.detail) line.append(make("span", status.detail, "status-detail"));
    outcome.append(line);
    if (response?.type === "accepted" && response.choice) {            // what he approved, in the item's own words
      const chosen = choicesFor(item).find(choice => choice.value === response.choice || choice.rawLabel === response.choice);
      const words = chosen?.rawLabel || (response.choice !== RECOMMENDED ? response.choice : "");
      if (words) outcome.append(make("p", words, "response-choice"));
    }
    if (response?.note) outcome.append(make("p", (response.type === "waiting" || response.type === "answered" ? "Your reply: " : "Your note: ") + response.note, "note text"));
    const button = (label, handler) => { const node = make("button", label, "quiet"); node.type = "button"; node.disabled = disabled; node.onclick = handler; quiet.append(node); };
    // An approval or reply recorded before the agent could be reached, or before this page sent them at all.
    // Offered on the version he answered: the message names that version, and the agent has published since otherwise.
    const answeredLatest = response?.version === (item.kind === "delivery" ? item.version : item.latest);
    if (response && answeredLatest && status.told === false && resend && responseTarget(item).session) button("Send to agent", resend);
    if (response) button("Reopen", () => send("reopen"));
    if (quiet.childNodes.length) outcome.append(quiet);
    return outcome;
  }

  // The response on an item's own page: the panel while the item is open, what stands once he has responded.
  //   mount    the element the response is drawn into
  //   item     the item record the page was served with (`kind` "delivery" or "operation")
  //   stated   as for createResponsePanel
  //   changed  optional (item) => void, called with each record the service returns
  //   drawn    optional () => void, called after each redraw, for a page that arranges its own text around the panel
  // Returns {item: () => record, update: record => void, respond: (action, extra) => Promise<boolean>, writing: () => boolean}.
  function mountItemResponse(mount, {item, stated = false, changed, drawn}) {
    let current = item, busy = false, failed = "";
    const state = {};
    const accept = record => {
      current = {...record, kind: item.kind, version_count: record.version_count ?? record.versions?.length ?? current.version_count};
      changed?.(current);
    };
    async function respond(action, extra = {}) {
      if (busy) return false;
      busy = true; failed = ""; draw();
      let succeeded = false;
      try {
        const result = await respondToItem(responseTarget(current), action, extra);
        accept(result.record); succeeded = true;
      } catch (error) { failed = error.message + (state.note ? " Your note is still here." : ""); }
      finally { busy = false; draw(); }
      return succeeded;
    }
    async function run(work) {
      if (busy) return;
      busy = true; failed = ""; draw();
      try { accept(await work()); } catch (error) { failed = error.message; }
      finally { busy = false; draw(); }
    }
    window.addEventListener("status:ribbon-field", () => { if (!busy) draw(); });
    function draw() {
      const parts = [], response = current.kind === "delivery" ? current.response : current.triage;
      const typing = mount.contains(document.activeElement) && document.activeElement.classList.contains("response-note");
      const open = current.place === "needs_response" || (!current.asks && !current.withdrawn && current.place !== "with_agent" && current.place !== "not_now");
      const conversation = responseTarget(current).session ? conversationLink("agentcoord://thread/" + responseTarget(current).session) : null;
      // Opening a delivery's conversation is recorded as discussing it; it is not a response and moves nothing.
      if (conversation && current.kind === "delivery" && current.thread) {
        conversation.onclick = () => { request("/api/delivery-response", {id: current.id, action: "discuss"}).catch(() => {}); };
      }
      if (current.latest === false) parts.push(make("p", "Responses are given on the latest version.", "note"));
      else {
        if (response || current.withdrawn) {
          parts.push(createResponseOutcome(current, {disabled: busy, send: respond,
            resend: () => run(() => tellAgent(responseTarget(current), response))}));
        }
        if (open) {
          const {panel, utility} = createResponsePanel(current, {state, disabled: busy, stated, send: respond,
            mark: marks => run(() => markItem(responseTarget(current), marks))});
          if (conversation) utility.append(conversation);
          parts.push(panel);
        } else if (conversation) parts.push(conversation);
      }
      if (failed) { const alert = make("p", failed, "failure"); alert.setAttribute("role", "alert"); parts.push(alert); }
      mount.replaceChildren(...parts);
      mount.dataset.dirty = String(Boolean((state.note || "").trim()));
      if (typing) mount.querySelector(".response-note")?.focus();
      drawn?.();
    }
    draw();
    addEventListener("beforeunload", event => { if ((state.note || "").trim()) { event.preventDefault(); event.returnValue = ""; } });
    return {item: () => current, update: record => { accept(record); if (!busy) draw(); }, respond, writing: () => Boolean((state.note || "").trim())};
  }

  document.addEventListener("click", event => {
    for (const menu of document.querySelectorAll(".triage-snooze[open]")) {
      if (!menu.contains(event.target)) menu.open = false;
    }
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape") return;
    for (const menu of document.querySelectorAll(".triage-snooze[open]")) {
      menu.open = false;
      menu.querySelector("summary")?.focus();
    }
  });
  window.StatusControls = {make, reviewButton, time, moment, elapsed, shortDate, listTitle, fitTitles, conversationLink, addressText,
    createReviewMetadata, reviewAge, inlineText, appendReviewContext, pathTitle, createChoices, createLine, createPicker, createChevron, pickers, base, request, measure, localizeTimes, destination,
    DOMAINS, RECOMMENDED, CLOSE_REASONS, closeAction, choicesFor, responseTarget, respondToItem, tellAgent, markItem,
    responseCaption, responseStatus, createNotNow, createClose, createMarks, createResponsePanel, createResponseOutcome, mountItemResponse};
})();
