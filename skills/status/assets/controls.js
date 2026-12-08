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
    if (label === "Mark done") button.title = "Useful or resolved. No further action needed.";
    if (label === "Dismiss") button.title = "Reject this item or mark it as unhelpful.";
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
    if (!ask && item.interactive && item.work_type === "prototype") parts.push("Interactive");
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
  // The way to the conversation, as one quiet word; its full name stays for assistive technology and the tooltip.
  function discussLink(href) {
    const link = make("a", "Discuss", "quiet-link"); link.href = href;
    link.setAttribute("aria-label", "Discuss in Ribbon Field"); link.title = "Discuss in Ribbon Field";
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
  async function request(path, body) {
    let response;
    try {
      if (body !== undefined && !token) token = (await request("/api/config")).token;
      response = await fetch(base + path, {cache: "no-store", ...(body === undefined ? {} : {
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
  const WORK_TYPES = {staff_work: "Staff work", prototype: "Prototype", exploratory: "Exploratory", standing: "Standing"};
  const DOMAINS = {income: "Income", infra: "Infra", research: "Research", learning: "Learning", life: "Life", meta: "Meta"};
  const TRIAGE_WORDS = {accepted: "Accepted", answered: "Answered", absorbed: "Done", later: "Later", snoozed: "Snoozed", dismissed: "Dismissed", waiting: "Waiting on agent"};

  async function sendItemMessage({kind, id, session, label, text, mode = "hold"}) {
    const trimmed = String(text || "").trim();
    if (!trimmed) throw Error("Write a note or response for the agent first.");
    const formatted = mode === "answer"
      ? [
          `Response from the Status review page resolving ${label}:`,
          "",
          trimmed,
          "",
          "This item has been marked Answered on Status. Carry out this direction (or publish an updated version if follow-up review is required).",
        ].join("\n")
      : [
          `Revision / steering request from the Status review page on ${label}:`,
          "",
          trimmed,
          "",
          "Act on this and publish an updated version on Status (or mark your thread finished if no further review is needed).",
        ].join("\n");
    const rf = window.StatusAsks?.ribbonField;
    if (rf) await rf.connect();
    if (!rf || rf.local) {
      return request("/api/item-message", {kind, id, message: formatted});
    }
    return rf.queueMessage(session, {
      message: formatted,
      requestId: `review-page-${mode === "answer" ? "answer" : "hold"}-` + crypto.randomUUID(),
    });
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
  function createSnooze(onChoose, disabled = false) {
    const menu = make("details", null, "ask-snooze triage-snooze");
    const summary = make("summary", "Snooze");
    summary.setAttribute("aria-label", "Snooze until a later date"); summary.append(createChevron());
    const choices = make("div", null, "ask-snooze-choices");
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
    picker.setAttribute("aria-label", "Snooze until date");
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
    menu.append(summary, choices);
    menu.addEventListener("toggle", () => {
      if (!menu.open) return;
      for (const other of document.querySelectorAll(".triage-snooze[open]")) if (other !== menu) other.open = false;
    });
    return menu;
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
  window.StatusControls = {make, reviewButton, time, moment, elapsed, shortDate, listTitle, fitTitles, discussLink, addressText,
    createReviewMetadata, reviewAge, inlineText, appendReviewContext, pathTitle, createChoices, createLine, createPicker, createChevron, createSnooze, pickers, base, request, measure, localizeTimes, destination,
    sendItemMessage, WORK_TYPES, DOMAINS, TRIAGE_WORDS};
})();
