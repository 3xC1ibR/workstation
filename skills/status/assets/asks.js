"use strict";
// Asks belong to Ribbon Field. This component shows one ask in full and, when this browser is paired with
// Ribbon Field on the same address, sends the user's resolution straight to Ribbon Field. Nothing is stored here.
(() => {
  const {base, make, elapsed, listTitle, fitTitles, addressText, createChoices, createLine, createChevron, createReviewMetadata, reviewAge, inlineText, appendReviewContext, request, measure, destination} = window.StatusControls;
  const LABELS = {answered: "Send", done: "Done", not_done: "Not done", approved: "Approve", declined: "Decline",
                  accepted: "Accept", changes_requested: "Request changes", granted: "Grant", dismissed: "Dismiss"};
  const OUTCOMES = {answered: "Answered", done: "Marked done", not_done: "Marked not done", approved: "Approved", declined: "Declined",
                    accepted: "Accepted", changes_requested: "Changes requested", granted: "Granted", dismissed: "Dismissed", snoozed: "Not now"};
  // The form contract is identical in Ribbon Field and Status; each host owns submission and drafts.
  function structuredAskForm(document, fields, values = {}, {disabled = false, prefix = "ask"} = {}) {
    const node = (tag, text, className) => {
      const item = document.createElement(tag);
      if (text != null) item.textContent = text;
      if (className) item.className = className;
      return item;
    };
    const element = node("div", null, "ask-fields"), controls = [], checks = [];
    for (const [index, field] of fields.entries()) {
      const key = field.id, kind = field.type === "bool" ? "boolean" : field.type;
      if (!Object.hasOwn(values, key)) Object.defineProperty(values, key, {value: field.default ?? null, writable: true, enumerable: true, configurable: true});
      const section = node("div", null, "ask-field"), label = node("label", (field.label || field.name || key) + (field.required ? " *" : ""));
      const id = `${prefix}-field-${index}`, error = node("p", null, "ask-field-error");
      error.id = id + "-error"; error.hidden = true; error.setAttribute("role", "alert");
      section.dataset.fieldId = key;
      const line = node("div", null, "ask-field-control");
      section.append(label, line);
      const interactive = [], refreshers = [];
      const change = value => {
        values[key] = value;
        error.hidden = true;
        for (const refresh of refreshers) refresh();
      };
      const register = input => {
        input.disabled = disabled;
        controls.push(input); interactive.push(input);
        input.setAttribute("aria-describedby", (field.help_text ? id + "-help " : "") + id + "-error");
        return input;
      };
      const button = (text, handler) => {
        const control = register(node("button", text)); control.type = "button"; control.onclick = handler; return control;
      };
      const numeric = kind === "number" || kind === "rating";
      const min = field.min ?? undefined, max = field.max ?? undefined;
      const ranged = kind === "rating" && Number.isFinite(min) && Number.isFinite(max) && max >= min;
      const compact = ranged && Number.isInteger(min) && Number.isInteger(max) && max >= min && max - min <= 12 && (field.step == null || field.step === 1);
      if (compact || kind === "boolean") {
        const group = node("div", null, "ask-field-choices"); group.id = id;
        group.setAttribute("role", "group"); group.setAttribute("aria-label", label.textContent);
        const options = kind === "boolean" ? [[true, "Yes"], [false, "No"]]
          : Array.from({length: max - min + 1}, (_, offset) => [min + offset, String(min + offset)]);
        for (const [value, text] of options) {
          const choice = button(text, () => change(values[key] === value && !field.required ? null : value));
          choice.setAttribute("aria-label", (field.label || field.name || key) + ": " + text);
          refreshers.push(() => choice.setAttribute("aria-pressed", String(values[key] === value)));
          group.append(choice);
        }
        line.append(group);
      } else {
        let input;
        if (kind === "select") {
          input = register(node("select"));
          const blank = node("option", "Choose…"); blank.value = ""; input.append(blank);
          (field.options || []).forEach((raw, position) => {
            const option = typeof raw === "string" ? {value: raw, label: raw} : raw;
            const item = node("option", option.label); item.value = String(position); input.append(item);
          });
          const optionValues = (field.options || []).map(option => typeof option === "string" ? option : option.value);
          input.value = values[key] == null ? "" : String(optionValues.findIndex(value => value === values[key]));
          input.onchange = () => change(input.value === "" ? null : optionValues[Number(input.value)]);
        } else {
          input = register(node(kind === "textarea" ? "textarea" : "input"));
          if (kind !== "textarea") input.type = numeric ? "number" : kind;
          if (numeric) {
            if (min != null) input.min = String(min);
            if (max != null) input.max = String(max);
            input.step = String(field.step ?? "any"); input.placeholder = "Not set"; input.inputMode = "decimal";
          }
          input.value = values[key] == null ? "" : String(values[key]);
          input.oninput = () => change(input.value === "" ? null : numeric ? Number(input.value) : input.value);
        }
        input.id = id; label.htmlFor = id; input.required = Boolean(field.required);
        input.setAttribute("aria-label", field.label || field.name || key);
        if (ranged) {
          const slider = register(node("input")); slider.type = "range"; slider.min = String(min); slider.max = String(max);
          slider.step = String(field.step ?? 1); slider.setAttribute("aria-label", label.textContent + " slider");
          slider.oninput = () => change(Number(slider.value));
          refreshers.push(() => {
            slider.value = String(values[key] ?? min);
            slider.setAttribute("aria-valuetext", values[key] == null ? "Not set" : String(values[key]) + (field.unit || ""));
            input.value = values[key] == null ? "" : String(values[key]);
          });
          line.append(slider);
        }
        line.append(input);
      }
      if (field.unit) line.append(node("span", field.unit, "ask-field-unit"));
      if (ranged && !compact && !field.required) line.append(button("Clear", () => change(null)));
      if (field.help_text) { const help = node("p", field.help_text, "ask-field-help"); help.id = id + "-help"; section.append(help); }
      section.append(error); element.append(section);
      for (const refresh of refreshers) refresh();
      checks.push(() => {
        const value = values[key];
        let message = field.required && (value == null || typeof value === "string" && !value.trim()) ? "Please fill in this field." : "";
        if (!message && numeric && value != null && (!Number.isFinite(value) || (min != null && value < min) || (max != null && value > max))) {
          message = "Enter a number" + (min != null ? " from " + min : "") + (max != null ? " to " + max : "") + ".";
        }
        error.textContent = message; error.hidden = !message;
        for (const input of interactive) input.setAttribute("aria-invalid", String(Boolean(message)));
        return message ? interactive[0] : null;
      });
    }
    return {element, controls, values, validate() {
      const failed = checks.map(check => check()).filter(Boolean);
      failed[0]?.focus(); return !failed.length;
    }};
  }
  function structuredAskValues(document, fields, values) {
    const list = document.createElement("dl"); list.className = "ask-values";
    for (const field of fields || []) {
      const value = values?.[field.id]; if (value == null) continue;
      const label = document.createElement("dt"), text = document.createElement("dd");
      label.textContent = field.label || field.name || field.id;
      const option = (field.options || []).find(option => typeof option === "string" ? option === value : option.value === value);
      text.textContent = typeof value === "boolean" ? value ? "Yes" : "No" : String(option?.label ?? value) + (field.unit === "%" ? "%" : field.unit ? " " + field.unit : "");
      list.append(label, text);
    }
    return list;
  }

  const drafts = new Map();          // ask id -> {open, text, option, error, busy}; survives list refreshes
  const draft = id => drafts.get(id) || drafts.set(id, {open: false, text: "", option: null, error: "", busy: false}).get(id);
  let stripObserver = null;
  let connection = null;             // {state: "local"} | {state: "ready", token} | {state: "unpaired"} | {state: "elsewhere"}
  const LOCAL = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);

  // Whether this page sends through the Status service on this Mac or through its own Ribbon Field pairing.
  // Pages redraw on "status:ribbon-field" once it is known, so a response that cannot arrive is never offered.
  // Pairing is the exception: it tells each pairing form ("paired"), and the form replaces its own unavailable
  // controls where they stand. A page redraw then would rebuild the list around them.
  let announcedState = "", pairingBusy = false;
  const announce = value => {
    const next = value ? `${value.state}:${value.reachable !== false}:${value.askReopen === true}` : "";
    if (next !== announcedState) {
      announcedState = next;
      if (!pairingBusy) window.dispatchEvent(new CustomEvent("status:ribbon-field"));
    }
    return value;
  };
  async function connect(renew = false) {
    if (connection && !renew) return connection;
    // Wherever this page is served, the Status service says first whether it forwards to Ribbon Field on this Mac;
    // then no pairing is needed.
    try {
      const config = await request("/api/config");
      if (config.local_forwarding === true) return announce(connection = {state: "local", reachable: config.ribbon_field_reachable !== false,
        askReopen: config.ask_reopen === true});
    } catch { /* A failed check still permits the browser's existing Ribbon Field pairing. */ }
    if (LOCAL) return announce(connection = {state: "local", reachable: true});
    try {
      const response = await fetch("/api/browser/config", {cache: "no-store", credentials: "same-origin"});
      const body = await response.json().catch(() => null);
      connection = response.ok && body && typeof body.token === "string" && "askKinds" in body ? {state: "ready", token: body.token, askOwners: body.askOwners === true, askReopen: body.askReopen === true}
        : response.status === 401 ? {state: "unpaired"} : {state: "elsewhere"};
    } catch { connection = {state: "elsewhere"}; }
    return announce(connection);
  }
  // Pairing secrets stay in this form and the POST body, never in navigation, storage or request URLs.
  function extractPairingToken(value) {
    const text = value.trim();
    let parameters;
    if (/^https?:\/\//i.test(text)) {
      const link = new URL(text);
      if (link.origin !== location.origin || link.pathname !== "/pair" || link.username || link.password) {
        throw Error("Use a pairing link from this Mac and address.");
      }
      parameters = new URLSearchParams(link.hash.slice(1));
      if (!parameters.has("pair")) parameters = link.searchParams;
    } else if (/^#?pair=/.test(text)) parameters = new URLSearchParams(text.replace(/^#/, ""));
    const token = parameters ? parameters.getAll("pair").length === 1 && parameters.get("pair") : text;
    if (typeof token !== "string" || !/^[A-Za-z0-9_-]{1,100}$/.test(token)) {
      throw Error("Paste a pairing link or token from Remote access in Ribbon Field on your Mac.");
    }
    return token;
  }
  function pairingDeviceName() {
    const platform = navigator.platform || "", agent = navigator.userAgent || "";
    if (/iPad/i.test(platform + " " + agent) || /Mac/i.test(platform) && navigator.maxTouchPoints > 1) return "Status on iPad";
    if (/iPhone/i.test(platform + " " + agent)) return "Status on iPhone";
    return /Android|Mobile/i.test(agent) ? "Status mobile" : "Status browser";
  }
  // paired() runs once this browser is paired. It replaces the controls this form stood in for, and nothing else.
  function createPairingForm(paired) {
    const form = make("form", null, "ribbon-pairing"); form.method = "post";
    form.append(make("p", "To answer here, create a pairing link in Ribbon Field on your Mac, then paste it below."));
    const field = (text, input) => {
      const label = make("label"); label.append(make("span", text), input); form.append(label);
    };
    const link = make("input"); link.type = "text"; link.required = true; link.maxLength = 4096;
    link.autocomplete = "off"; link.autocapitalize = "off"; link.spellcheck = false; link.setAttribute("autocorrect", "off");
    link.placeholder = "Paste a pairing link or token";
    field("Pairing link or token", link);
    const name = make("input"); name.type = "text"; name.maxLength = 80; name.autocomplete = "off";
    const defaultName = pairingDeviceName(); name.value = defaultName; name.placeholder = defaultName;
    field("Device name", name);
    const submit = make("button", "Pair this browser", "primary"); submit.type = "submit";
    const fallback = make("a", "Open Ribbon Field", "quiet-link"); fallback.href = "/";
    const actions = make("div", null, "pairing-actions"); actions.append(submit, fallback);
    const error = make("p", null, "failure-text"); error.hidden = true; error.setAttribute("role", "alert");
    form.append(actions, error);
    form.addEventListener("paired", paired);
    form.onsubmit = async event => {
      event.preventDefault();
      if (pairingBusy) return;
      error.hidden = true;
      try {
        const token = extractPairingToken(link.value);
        const deviceName = name.value.replace(/[\u0000-\u001f\u007f]/g, "").trim() || defaultName;
        if (deviceName.length > 80) throw Error("Give this device a name of 1–80 characters.");
        pairingBusy = true; submit.disabled = true; submit.textContent = "Pairing…";
        const response = await fetch("/api/remote/pair", {method: "POST", credentials: "same-origin", cache: "no-store",
          headers: {"Content-Type": "application/json"}, body: JSON.stringify({token, name: deviceName})})
          .catch(() => { throw Error("Could not reach Ribbon Field. Your link is still here; try again."); });
        const result = await response.json().catch(() => ({}));
        if (!response.ok || result.paired !== true) throw Error(result.error || "Ribbon Field could not pair this browser. Create a fresh link on your Mac.");
        const current = await connect(true);
        if (!["ready", "local"].includes(current.state)) throw Error("Ribbon Field paired this browser, but could not connect. Open Ribbon Field to check the connection.");
        // Replace only the unavailable controls. The queue, selection, context and existing drafts stay in place.
        document.querySelectorAll(".ribbon-pairing").forEach(node => node.dispatchEvent(new Event("paired")));
      } catch (failure) {
        error.textContent = failure.message || "Could not reach Ribbon Field. Your link is still here; try again.";
        error.hidden = false;
      } finally {
        pairingBusy = false; submit.disabled = false; submit.textContent = "Pair this browser";
      }
    };
    return form;
  }
  async function ribbonRequest(path, body, headers = {}, retried = false) {
    const {state, token} = await connect();
    if (state === "unpaired") throw Error("This browser is not paired with Ribbon Field. Pair it in Ribbon Field on your Mac, or send from the Mac.");
    if (state !== "ready") throw Error("Ribbon Field is not reachable from this address. Send from the Mac.");
    let response;
    try {
      response = await fetch(path, {method: body === undefined ? "GET" : "POST", cache: "no-store", credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-Agent-Coord-Token": token, ...headers}, body: JSON.stringify(body)});
    } catch { throw Error("Could not reach Ribbon Field. Your text is still here; try again."); }
    if (response.status === 403 && !retried) { await connect(true); return ribbonRequest(path, body, headers, true); }     // Ribbon Field restarted
    const result = await response.json().catch(() => ({}));
    if (response.status === 401) {
      connection = {state: "unpaired"};
      throw Object.assign(Error("This browser is no longer paired with Ribbon Field."), {status: 401});
    }
    if (!response.ok) throw Object.assign(Error(result.error || "Ribbon Field did not accept this. Your text is still here."), {status: response.status, code: result.code});
    return result;
  }

  // session_id is provenance. Only a pre-ownership backend omits the owner field.
  const ownerOf = ask => Object.hasOwn(ask, "owner_session_id") ? ask.owner_session_id : ask.role_id ? null : ask.session_id;
  const roleOwned = ask => Boolean(ask.role_id) || ownerOf(ask) !== ask.session_id;
  const roleName = ask => ask.role_name || "Workspace role";
  const threadLink = ask => roleOwned(ask)
    ? (ownerOf(ask) ? "agentcoord://thread/" + encodeURIComponent(ownerOf(ask)) : null) : ask.thread_link;

  function updateOwnership(ask, result) {
    if (!ask || !result || !Object.hasOwn(result, "owner_session_id")) return;
    if (ownerOf(ask) !== ownerOf(result)) ask.thread_title = null;
    for (const key of ["role_id", "role_name", "owner_session_id"]) ask[key] = result[key];
    ask.thread_link = threadLink(ask);
  }

  async function requireRoleSupport() {
    if (!connection.askOwners && !(await connect(true)).askOwners) {
      throw Object.assign(Error("Update Ribbon Field to respond to role asks here."), {status: 503});
    }
  }

  async function openAsk(ask) {
    const current = await ribbonRequest(`/api/browser/asks/${ask.id}`);
    if (current.id !== ask.id || current.status !== "open") throw Error("This ask is no longer open. Refresh the page.");
    if (roleOwned(ask) && !roleOwned(current)) throw Error("Ribbon Field could not verify the role. Refresh and try again.");
    return current;
  }

  async function sendReply(ask, text, requestId, local) {
    let result;
    if (local) {
      result = await request("/api/ask-reply", {id: ask.id, text, requestId});
    } else {
      const current = await openAsk(ask), owner = ownerOf(current);
      if (!owner) throw Object.assign(Error("This role has no holder. You can still answer the ask for the next holder."),
        {code: "ask_owner_changed"});
      if (!roleOwned(current)) {
        if (owner !== ownerOf(ask)) throw Error("The asking conversation changed. Refresh the page.");
        return queueMessage(owner, {message: replyMessage(ask, text), requestId});
      }
      await requireRoleSupport();
      result = await ribbonRequest(`/api/browser/asks/${ask.id}/reply`, {text, requestId, owner_session_id: owner});
      if (result.reply_delivery?.thread_id !== owner) throw Error("Ribbon Field did not confirm the recipient. Check the conversation.");
    }
    if ((roleOwned(ask) || result.reply_delivery) && (result.id !== ask.id || result.reply_delivery?.request_id !== requestId)) {
      throw Error("Ribbon Field did not confirm this reply. Check the conversation before retrying.");
    }
    return result;
  }

  function recordActionFailure(ask, action, error, local) {
    if (local && error.status && error.status !== 403) return; // Status already recorded the loopback failure.
    void request("/api/ask-action-failure", {id: ask.id, action, status: error.status || 0,
      source: local ? "status-connection" : "paired-browser"}, {keepalive: true}).catch(() => {});
  }

  async function reopenAsk(ask) {
    const local = (await connect()).state === "local";
    try {
      if (!local && roleOwned(ask)) await requireRoleSupport();
      const result = local ? await request("/api/ask-reopen", {id: ask.id, roleExpected: roleOwned(ask) || undefined})
        : await ribbonRequest(`/api/browser/asks/${ask.id}/reopen`, {});
      if (result.id !== ask.id || result.status !== "open") {
        throw Object.assign(Error("Ribbon Field did not confirm the reopen. Refresh to check where the ask is."), local ? {} : {status: 502});
      }
      updateOwnership(ask, result);
      void measure({type: "ask_resolution", view: "review", item_kind: "ask", item: String(ask.id), action: "reopened"});
      return result;
    } catch (error) {
      recordActionFailure(ask, "reopen", error, local);
      if (!local && !error.status) throw Error("Could not reach Ribbon Field. Try again.");
      throw error;
    }
  }

  function reopenConversation(id) {
    return ribbonRequest("/api/browser/threads/" + id, {attention: "now", quiet: false}, {Prefer: "return=minimal"});
  }

  async function prepareConversationQueue(id, {requireClear = true} = {}) {
    const session = "/api/browser/sessions/" + id;
    await reopenConversation(id);
    const detail = await ribbonRequest(session + "?limit=1", undefined, {"X-Agent-Coord-History-View": "recent"});
    const rows = detail?.queuedMessages;
    if (!Array.isArray(rows)) throw Error("Ribbon Field did not return the conversation's queue.");
    if (rows.some(row => row.state === "paused")) {
      // Resume affects every row. Leave failures, uncertain sends and active sends for review.
      const closed = row => row.state === "paused" && row.error === "The thread closed. Reopen it to resume queued messages.";
      if (rows.every(row => row.state === "queued" || closed(row))) {
        await ribbonRequest(session + "/queue", {action: "resume"});
      } else if (requireClear) {
        throw Error("Review the paused queue in Ribbon Field before sending this message.");
      }
    }
    return session + "/queue";
  }

  async function queueMessage(sessionId, body) {
    if (!sessionId) throw Error("This item has no linked Ribbon Field conversation.");
    return ribbonRequest(await prepareConversationQueue(encodeURIComponent(sessionId)), body);
  }

  const LINK = /(https?:\/\/[^\s<>"')\]]+)/g;
  // A page of the review page or another application on this host opens in this tab; any other address in a new one.
  function linkTo(link, address, publicUrl) {
    const target = destination(address, publicUrl);
    if (target && (target.kind === "page" || target.kind === "application")) link.href = target.href;
    else { link.href = address; link.target = "_blank"; link.rel = "noreferrer noopener"; }
    return link;
  }
  function linked(node, text, publicUrl, references = {}) {
    text.split(LINK).forEach((part, index) => {
      if (index % 2 === 0) { node.append(part); return; }
      const address = part.replace(/[.,;:]+$/, "");
      if (Object.hasOwn(references, address)) {
        const route = references[address];
        if (route) {
          const link = addressText(make("a"), address);
          link.href = base + route; link.target = "_top";
          node.append(link, part.slice(address.length));
        } else node.append(part);
        return;
      }
      node.append(linkTo(addressText(make("a"), address), address, publicUrl), part.slice(address.length));
    });
    return node;
  }
  // The agent's text, with web addresses linked. A line that begins with a number becomes a step with a hanging indent.
  function prose(text, className, publicUrl, references) {
    const block = make("div", null, className);
    for (const paragraph of text.split(/\n{2,}/)) {
      let plain = [];
      const flush = () => { if (plain.length) block.append(linked(make("p"), plain.join("\n"), publicUrl, references)); plain = []; };
      for (const line of paragraph.split("\n")) {
        const step = line.match(/^\s*(\d{1,2}[.)])\s+(.*)$/);
        if (step) { flush(); const node = make("p", null, "step"); node.append(make("span", step[1]), linked(make("span"), step[2], publicUrl, references)); block.append(node); }
        else plain.push(line);
      }
      flush();
    }
    return block;
  }
  // The same words the Status service sends on the local address (ribbon_field_asks.reply_message).
  const replyMessage = (ask, text) => `Reply to ask #${ask.id} (${ask.title}), sent from the review page without resolving it:\n\n${text}\n\n` +
    `Ask #${ask.id} is still open. Resolve it, replace it or withdraw it once you have acted on this reply.`;
  const snoozeChoices = () => {
    const tomorrow = new Date(); tomorrow.setDate(tomorrow.getDate() + 1); tomorrow.setHours(9, 0, 0, 0);
    return [["For 1 hour", Date.now() + 3600e3], ["For 3 hours", Date.now() + 3 * 3600e3], ["Until tomorrow, 9 AM", tomorrow.getTime()],
            ["For a week", Date.now() + 7 * 86400e3]];
  };

  // Related reports of an ask, or the open asks of an item, as one labelled block. A list row passes `compact`
  // and gets a single quiet link; the full list belongs to the item being answered. Without the Related label
  // (`labelled: false`) each link names what it opens: "Read report: <title>".
  function appendRelatedLinks(parent, item, {compact = false, labelled = true} = {}) {
    const links = [];
    for (const report of item.related_items || []) {
      const verb = report.path.startsWith("/deliveries/") ? "Read delivery" : "Read report";
      const link = make("a", labelled ? report.title : verb + ": " + report.title);
      link.href = base + report.path;
      link.title = report.title;
      link.setAttribute("aria-label", verb + ": " + report.title);
      links.push(link);
    }
    const asks = item.open_asks || [];
    if (compact && asks.length > 1) {
      const link = make("a", `${asks.length} open asks`);
      link.href = base + "/?mode=all#ask-" + asks[0].id;
      link.title = asks.map(ask => ask.title).join("\n");
      link.setAttribute("aria-label", "Open asks: " + asks.map(ask => ask.title).join("; "));
      links.push(link);
    } else for (const ask of asks) {
      const link = make("a", compact ? "Open ask" : ask.title);
      link.href = base + "/?mode=all#ask-" + ask.id;
      link.title = ask.title;
      link.setAttribute("aria-label", "Open ask: " + ask.title);
      links.push(link);
    }
    if (!links.length) return null;
    const block = make(compact ? "p" : "div", null, "related-links");
    if (!compact && labelled) block.append(make("h3", item.related_items?.length ? "Related" : asks.length === 1 ? "Open ask" : "Open asks", "margin-label"));
    for (const link of links) { link.target = "_top"; block.append(link); }
    parent.append(block);
    return block;
  }

  // Build one ask row. The review page also supplies a callback for dismissed asks that can reopen.
  // `metaControl` is a control the host sets at the end of the metadata line: on the Triage sheet, the one that opens
  // the ask's linked report beside the response.
  function createAskRow(ask, {changed, reopened, publicUrl, within, currentPath, defaultOpen = false, metaControl = null, intro = null}) {
    const state = draft(ask.id), item = make("li", null, "row ask");
    if (defaultOpen && !state.open) state.open = true;
    item.dataset.readingKind = "ask"; item.dataset.readingId = ask.id;
    item.dataset.key = "ask-" + ask.id; item.dataset.kind = "ask"; item.dataset.state = ask.blocking ? "blocking" : "waiting";
    const marker = make("span", null, "marker"); marker.setAttribute("aria-hidden", "true"); marker.append(createChevron());
    const main = make("div", null, "row-main"), toggle = make("button", null, "ask-toggle"), heading = make("h3", null, "ask-heading");
    const role = roleOwned(ask), vacant = role && !ownerOf(ask);
    const sourceText = role ? roleName(ask) : within !== "operation" ? (ask.thread_title || ask.project_label || "") : "";
    const ageStamp = reviewAge(ask.created_at);
    const aside = make("span", null, "row-aside"); if (ageStamp) aside.append(ageStamp);
    toggle.type = "button"; toggle.append(make("span", listTitle(ask.title), "row-title"));
    const closed = Boolean(ask.status && !["open", "snoozed"].includes(ask.status));
    const dismissed = ask.status === "resolved" && ask.resolution === "dismissed";
    const outcome = closed && make("span", OUTCOMES[ask.resolution] || (ask.status === "withdrawn" ? "Withdrawn" : "Resolved"), "tone-quiet");
    const meta = make("p", null, "row-meta"); meta.append(createReviewMetadata(ask, {ask: true, outcome}));
    appendReviewContext(meta, ask.created_at, sourceText);
    toggle.setAttribute("aria-label", `${ask.title} · ${meta.textContent}`);
    if (metaControl) meta.append(metaControl);
    // The age stays beside the first title line; metadata has the full row width.
    const body = make("div", null, "ask-detail"); body.id = `ask-${ask.id}-detail`;
    toggle.setAttribute("aria-controls", body.id);
    heading.append(toggle);
    main.append(heading, meta, aside);
    item.append(marker, main);
    if (within === "operation") {
      const jump = make("a", "Open ask");
      jump.href = base + "/?mode=all#ask-" + ask.id;
      jump.target = "_top";
      meta.prepend(jump, " · ");
    }
    const related = {...ask, related_items: ask.related_items?.filter(item => item.path !== currentPath)};
    if (intro) main.append(intro);
    main.append(body);


    async function resolve(payload, action) {
      if (state.busy) return;
      const recordReading = window.StatusReading?.stage("ask", ask.id);
      const local = connection?.state === "local";
      state.busy = true; state.error = ""; draw();
      try {
        let result;
        if (local) {
          result = await request("/api/ask-resolution", {id: ask.id, body: payload, snooze: payload.until !== undefined, roleExpected: role || undefined});
        } else {
          const path = `/api/browser/asks/${ask.id}`;
          if (role && payload.until === undefined) await requireRoleSupport();
          if (payload.until === undefined && (payload.resolution !== "dismissed" || payload.values)) {
            const current = await openAsk(ask);
            if (!roleOwned(current) && ownerOf(current)) {
              const thread = encodeURIComponent(ownerOf(current));
              // Ask resolutions enter the inbox independently of the composer queue.
              if (current.thread_closed) await prepareConversationQueue(thread, {requireClear: false});
              else if (payload.values) await reopenConversation(thread);
            }
          }
          result = await ribbonRequest(payload.until === undefined ? path : path + "/snooze", payload);
        }
        if (role && action !== "snoozed" && (result.id !== ask.id || result.status !== "resolved" ||
            !Object.hasOwn(result, "owner_session_id") || !Object.hasOwn(result, "answer_message_id"))) {
          throw Error("Ribbon Field did not confirm this resolution. Refresh to check the ask.");
        }
        updateOwnership(ask, result);
        recordReading?.();
        drafts.delete(ask.id);
        measure({type: "ask_resolution", view: "review", item_kind: "ask", item: String(ask.id), action});
        const undo = action === "dismissed" && connection?.askReopen ? () => reopenAsk(ask) : null;
        const outcome = OUTCOMES[action] || "Resolved";
        const message = action === "snoozed" ? "Not now. Ribbon Field will show it again later."
          : !roleOwned(ask) ? `${outcome}. Ribbon Field has told the agent.`
          : result.answer_message_id === null ? `${outcome} · Saved for the next holder of ${roleName(ask)}.`
          : `${outcome} · Sent to the holder of ${roleName(ask)}.`;
        changed(message, ask.id, {action, undo});
      } catch (error) {
        recordActionFailure(ask, action === "dismissed" ? "dismiss" : "resolve", error, local);
        state.busy = false; state.error = error.message; draw();
        if (action === "dismissed") body.querySelector(".ask-dismiss button")?.focus({preventScroll: true});
      }
    }

    function reopenControls() {
      if (connection?.state === "unpaired") return createPairingForm(() => draw());
      if (!connection?.askReopen) return null;
      const button = make("button", state.busy ? "Reopening…" : "Reopen", "secondary ask-reopen");
      button.type = "button"; button.disabled = state.busy;
      button.onclick = async () => {
        if (state.busy) return;
        state.busy = true; state.error = ""; draw();
        try { await reopenAsk(ask); }
        catch (error) {
          state.busy = false; state.error = error.message; draw();
          body.querySelector(".ask-reopen")?.focus({preventScroll: true});
          return;
        }
        drafts.delete(ask.id);
        reopened(ask);
      };
      return button;
    }

    function controls() {
      const panel = make("div", null, "ask-response");
      const add = (parent, label, handler, className) => {
        const button = make("button", label, className || ""); button.type = "button"; button.disabled = state.busy; button.onclick = handler;
        parent.append(button); return button;
      };
      const structured = ask.fields?.length ? structuredAskForm(document, ask.fields, state.values ||= {}, {disabled: state.busy, prefix: "ask-" + ask.id}) : null;
      if (structured) panel.append(structured.element);
      let sendButton = null, replyButton = null;
      const resolutionButtons = [];
      // A listing without resolutions comes from a Ribbon Field that predates ask kinds, when every ask was a
      // decision. Ribbon Field answers such an ask with Send or dismisses it, so the page offers the same two.
      const resolutions = ask.resolutions?.length ? ask.resolutions : ["answered", "dismissed"];
      // What he has written decides the solid button: a resolution while the field is empty, the reply once it holds
      // words and no offered resolution takes them as the answer.
      const updateAvailability = () => {
        if (sendButton) sendButton.disabled = state.busy || (!structured && !state.option && !state.text.trim());
        const replying = !vacant && Boolean(state.text.trim()) && !sendButton && !structured;
        if (replyButton) { replyButton.className = replying ? "primary" : "secondary"; replyButton.dataset.armed = String(Boolean(state.text.trim())); }
        resolutionButtons.forEach((button, index) => { button.className = !replying && index === 0 ? "primary" : "secondary"; });
      };
      const decision = resolutions.includes("answered"), options = ask.options || [];
      if (decision && options.length) panel.append(createChoices(`ask-${ask.id}-choice`, "Choices", options.map(option => ({value: option, label: option})),
        state.option, state.busy, option => { state.option = option; updateAvailability(); }));
      const field = createLine("ask-note", state.text, structured || (vacant && !decision) ? "Optional note" : !decision ? "Reply or note for the agent" : options.length ? "Other answer or note" : "Your answer",
        structured ? "Optional note" : decision ? "Your answer or a note" : "Note for the agent", 8000, text => { state.text = text; updateAvailability(); });
      field.disabled = state.busy;
      const composer = make("div", null, "ask-composer"), footer = make("div", null, "ask-composer-footer");
      if (structured) {
        const feedback = make("a", "Feedback", "ask-feedback");
        feedback.href = new URL("/feedback?application=status", document.querySelector('script[data-application="status"][src$="/sdk/feedback.js"]')?.src || location.origin).href;
        feedback.target = "_blank"; feedback.rel = "noopener";
        feedback.title = "Report a bug or request a feature";
        footer.append(feedback);
      }
      composer.append(field, footer);
      panel.append(composer);
      const buttons = make("div", null, "ask-buttons"), note = () => (state.text.trim() ? {note: state.text.trim()} : {});
      // Send resolves the chosen option or written answer. It is unavailable until one exists.
      const answer = () => {
        if (structured) {
          if (!structured.validate()) return;
          resolve({resolution: "answered", values: {...structured.values}, ...(state.option ? {option: state.option, ...note()} : state.text.trim() ? {answer: state.text.trim()} : {})}, "answered");
          return;
        }
        if (state.option) resolve({resolution: "answered", option: state.option, ...note()}, "answered");
        else if (state.text.trim()) resolve({resolution: "answered", answer: state.text.trim()}, "answered");
        else (panel.querySelector(".choice input") || field).focus();
      };
      let primary = "primary";
      for (const resolution of resolutions) {
        if (resolution === "dismissed") continue;
        if (resolution === "answered") resolutionButtons.push(sendButton = add(buttons, LABELS.answered, answer, primary));
        else resolutionButtons.push(add(buttons, LABELS[resolution] || resolution.replace(/_/g, " "), () => { if (!structured || structured.validate()) resolve({resolution, ...note(), ...(structured ? {values: {...structured.values}} : {})}, resolution); }, primary));
        primary = "secondary";
      }
      // Keep one request ID for a draft through an uncertain response, including token renewal.
      const reply = async () => {
        const text = state.text.trim();
        if (!text) { field.focus(); return; }
        if (state.busy) return;
        const recordReading = window.StatusReading?.stage("ask", ask.id);
        state.busy = true; state.error = ""; draw();
        const local = connection?.state === "local";
        try {
          if (state.attempt?.text !== text) state.attempt = {text, id: "review-page-reply-" + crypto.randomUUID()};
          const result = await sendReply(ask, text, state.attempt.id, local);
          state.attempt = null;
          updateOwnership(ask, result);
          recordReading?.();
          state.text = ""; state.option = undefined; state.busy = false;
          await measure({type: "ask_resolution", view: "review", item_kind: "ask", item: String(ask.id), action: "replied"});
          ask.replied_at = new Date().toISOString();
          draw();
          const effect = result.status && result.status !== "open" ? "The ask has since closed." : "The ask stays open until the agent acts.";
          changed((roleOwned(ask) ? `Reply sent to the holder of ${roleName(ask)}. ` : "Replied in the conversation. ") + effect, null);
        } catch (error) {
          recordActionFailure(ask, "reply", error, local);
          state.busy = false; state.error = error.message; draw();
          if (local ? error.status === 409 : error.code === "ask_owner_changed") {
            state.attempt = null;
            changed(error.message, null);  // Reload ownership while preserving the unsent draft.
          }
        }
      };
      // The note travels with whichever answer is pressed; the reply sends it alone. The footer says so in one line.
      if (vacant) {
        footer.append(make("span", "This role is vacant. The next holder will receive your answer.", "ask-composer-caption"));
      } else {
        if (!structured) footer.append(make("span", "Sent with your answer, or", "ask-composer-caption"));
        replyButton = add(footer, "Reply without resolving", reply, "secondary");
        replyButton.title = role ? `Reply to the holder of ${roleName(ask)} and keep the ask open`
          : "Send your words to the agent's conversation and keep the ask open";
      }
      updateAvailability();
      const later = make("details", null, "ask-snooze"), menu = make("div", null, "ask-snooze-choices");
      const snooze = make("summary", "Not now"); snooze.append(createChevron());
      later.append(snooze, menu);
      for (const [label, until] of snoozeChoices()) add(menu, label, () => resolve({until: Math.floor(until / 1000)}, "snoozed"), "quiet");
      const utilities = make("div", null, "ask-utilities");
      utilities.append(later);
      buttons.append(utilities);
      panel.append(buttons);
      if (resolutions.includes("dismissed")) {
        const dismiss = () => resolve({resolution: "dismissed", ...note()}, "dismissed");
        if (reopened) {
          const end = make("div", null, "ask-dismiss");
          const button = add(end, "Dismiss", dismiss, "quiet");
          const effect = make("span", vacant ? "Closes the ask for the next holder." : "Closes the ask and tells the agent.", "ask-dismiss-effect");
          effect.id = `ask-${ask.id}-dismiss-effect`;
          button.setAttribute("aria-describedby", effect.id);
          end.append(effect); panel.append(end);
        } else add(utilities, "Dismiss", dismiss, "quiet");
      }
      requestAnimationFrame(() => {
        if (!buttons.isConnected || !buttons.closest(".triage-ask-mount")) return;
        stripObserver?.disconnect();
        stripObserver = new ResizeObserver(() => {
          if (!buttons.isConnected) { stripObserver.disconnect(); return; }
          document.getElementById("review-root")?.style.setProperty("--strip-clearance", `${buttons.getBoundingClientRect().height}px`);
        });
        stripObserver.observe(buttons);
      });
      return panel;
    }
    // What answering enables, and the place where the work is done, stay beside the controls.
    function lead() {
      const externalLink = /^https?:\/\//.test(ask.link || "") && !Object.hasOwn(ask.references || {}, ask.link);
      if (!ask.unblocks && !externalLink) return null;
      const block = make("div", null, "ask-lead");
      if (ask.unblocks) block.append(make("h3", "Unblocks", "margin-label"), linked(make("p"), ask.unblocks, publicUrl));
      if (externalLink) {
        const where = linkTo(make("a", ask.link), ask.link, publicUrl); where.title = ask.link;
        const line = make("p", null, "ask-lead-link"); line.append(where); block.append(line);
      }
      return block;
    }
    // The conversation itself is one step away for anything the controls here do not cover.
    const discuss = () => {
      const link = make("a", "Open conversation ↗", "quiet-link conversation-link"); link.href = threadLink(ask);
      link.title = role && ask.thread_title ? `Open ${ask.thread_title} in Ribbon Field` : "Open this conversation in Ribbon Field";
      return link;
    };
    // The open ask names its conversation beside the link to it, so the metadata line stays one line.
    const source = () => {
      const block = make("div", null, "ask-source");
      if (sourceText) block.append(make("h3", role ? "Role" : "From", "margin-label"), inlineText("p", sourceText));
      if (threadLink(ask)) block.append(discuss());
      return block;
    };
    function unavailable() {
      const note = make("div", null, "ask-unavailable");
      if (connection.state === "unpaired") {
        note.append(createPairingForm(() => note.replaceWith(controls())));
        return note;
      } else if (publicUrl && !location.href.startsWith(publicUrl)) {
        const address = make("a", publicUrl + "/"); address.href = publicUrl + "/";
        note.append("Answers are sent through Ribbon Field's tailnet address. Open this page at ", address, " to answer here, or answer in Ribbon Field.");
      } else note.append("Ribbon Field is not reachable at this address, so answer this ask in Ribbon Field.");
      if (threadLink(ask)) note.append(" ", discuss());
      return note;
    }
    function draw() {
      item.dataset.open = String(state.open); toggle.setAttribute("aria-expanded", String(state.open));
      body.hidden = !state.open;
      if (item.isConnected) fitTitles(item);             // an open ask shows its whole title
      if (!state.open) { body.replaceChildren(); return; }
      // The question and its context come first, then the response; why it matters and where it came from sit
      // beside them on a wide sheet and after them on a narrow one.
      const content = [], margin = make("aside", null, "ask-margin"), unblocks = lead();
      if (unblocks) margin.append(unblocks);
      // A wide sheet sets the related reports in the margin beside the response. A one-column sheet (a phone, a
      // narrow window, or the inspector open) reads them after the question and before the response, where a report
      // that must be read to answer is in reach; after the form they stood below every field and the fixed strip.
      const oneColumn = !matchMedia("(min-width: 1184px)").matches || document.getElementById("review-root")?.dataset.splitOpen === "true";
      const relatedBlock = oneColumn ? appendRelatedLinks(make("div"), related, {labelled: false}) : appendRelatedLinks(margin, related);
      margin.append(source());
      if (ask.detail) content.push(prose(ask.detail, "ask-text", publicUrl));
      if (ask.context) content.push(prose(ask.context, "ask-text ask-context", publicUrl, ask.references));
      if (oneColumn && relatedBlock) content.push(relatedBlock);
      if (closed) {
        content.push(structuredAskValues(document, ask.fields, ask.values));
        if (ask.values == null && ask.answer) content.push(prose(ask.answer, "ask-text", publicUrl));
        if (ask.note) content.push(prose(ask.note, "ask-text", publicUrl));
        if (dismissed && reopened) content.push(reopenControls());
      } else content.push(!connection ? make("p", "Checking Ribbon Field…", "note") : ["ready", "local"].includes(connection.state) ? controls() : unavailable());
      if (state.error) { const alert = make("p", state.error, "failure"); alert.setAttribute("role", "alert"); content.push(alert); }
      if (!closed && ask.replied_at) content.push(make("p", role ? `You replied ${elapsed(ask.replied_at)}. The ask is still open.`
        : `You replied in the conversation ${elapsed(ask.replied_at)}. The ask stays open until the agent acts.`, "note ask-replied"));
      const focused = body.contains(document.activeElement) && document.activeElement.className;
      const column = make("div", null, "ask-main"); column.append(...content.filter(Boolean));
      body.replaceChildren(column, margin);
      if (focused && focused.includes("ask-note")) body.querySelector(".ask-note")?.focus();
    }
    toggle.onclick = async () => {
      state.open = !state.open; draw();
      if (state.open && !connection) { await connect(); if (state.open) draw(); }
    };
    draw();
    if (state.open && !connection) connect().then(() => { if (state.open) draw(); });
    return item;
  }
  // True while the user is part-way through an answer, so a list refresh must not disturb it.
  const editing = () => pairingBusy || [...drafts.values()].some(state => state.busy) || Boolean(document.activeElement?.closest?.(".ask-detail"));
  // The same way to Ribbon Field serves messages about a selection (selection_messages.js).
  window.StatusAsks = {ownerOf, threadLink, updateOwnership, appendRelatedLinks, createAskRow, editing, ribbonField: {connect, queueMessage, createPairingForm,
    get state() { return LOCAL ? "local" : connection?.state || null; },
    get local() { return LOCAL || connection?.state === "local"; },
    get unreachable() { return connection?.state === "local" && connection.reachable === false; }}};
  connect().catch(() => {});              // known before he reaches a response, not when he presses one
})();
