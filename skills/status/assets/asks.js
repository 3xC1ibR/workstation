"use strict";
// Asks belong to Ribbon Field. This component shows one ask in full and, when this browser is paired with
// Ribbon Field on the same address, sends the user's resolution straight to Ribbon Field. Nothing is stored here.
(() => {
  const {base, make, elapsed, listTitle, fitTitles, addressText, createChoices, createLine, createChevron, createReviewMetadata, reviewAge, appendReviewContext, request, measure, destination} = window.StatusControls;
  const LABELS = {answered: "Send", done: "Done", not_done: "Not done", approved: "Approve", declined: "Decline",
                  accepted: "Accept", changes_requested: "Request changes", granted: "Grant", dismissed: "Dismiss"};
  const OUTCOMES = {answered: "Answered", done: "Marked done", not_done: "Marked not done", approved: "Approved", declined: "Declined",
                    accepted: "Accepted", changes_requested: "Changes requested", granted: "Granted", dismissed: "Dismissed", snoozed: "Snoozed"};
  const drafts = new Map();          // ask id -> {open, text, option, error, busy}; survives list refreshes
  const draft = id => drafts.get(id) || drafts.set(id, {open: false, text: "", option: null, error: "", busy: false}).get(id);
  let stripObserver = null;
  let connection = null;             // {state: "local"} | {state: "ready", token} | {state: "unpaired"} | {state: "elsewhere"}
  const LOCAL = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);

  // Ribbon Field answers at the root of the tailnet address this page shares. Anywhere else there is nothing to ask.
  async function connect(renew = false) {
    if (connection && !renew) return connection;
    // On this Mac the Status service forwards answers to Ribbon Field's loopback interface; no pairing is needed.
    if (LOCAL) return (connection = {state: "local"});
    try {
      const response = await fetch("/api/browser/config", {cache: "no-store", credentials: "same-origin"});
      const body = await response.json().catch(() => null);
      connection = response.ok && body && typeof body.token === "string" && "askKinds" in body ? {state: "ready", token: body.token}
        : response.status === 401 ? {state: "unpaired"} : {state: "elsewhere"};
    } catch { connection = {state: "elsewhere"}; }
    return connection;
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
    if (response.status === 401) { connection = {state: "unpaired"}; throw Error("This browser is no longer paired with Ribbon Field."); }
    if (!response.ok) throw Error(result.error || "Ribbon Field did not accept this. Your text is still here.");
    return result;
  }

  async function queueMessage(sessionId, body) {
    if (!sessionId) throw Error("This item has no linked Ribbon Field conversation.");
    const id = encodeURIComponent(sessionId), session = "/api/browser/sessions/" + id;
    await ribbonRequest("/api/browser/threads/" + id, {attention: "now", quiet: false}, {Prefer: "return=minimal"});
    const detail = await ribbonRequest(session + "?limit=1", undefined, {"X-Agent-Coord-History-View": "recent"});
    const rows = detail?.queuedMessages;
    if (!Array.isArray(rows)) throw Error("Ribbon Field did not return the conversation's queue.");
    if (rows.some(row => row.state === "paused")) {
      // Resume affects every row. Leave failures, uncertain sends and active sends for review.
      const closed = row => row.state === "paused" && row.error === "The thread closed. Reopen it to resume queued messages.";
      if (!rows.every(row => row.state === "queued" || closed(row))) {
        throw Error("Review the paused queue in Ribbon Field before sending this message.");
      }
      await ribbonRequest(session + "/queue", {action: "resume"});
    }
    return ribbonRequest(session + "/queue", body);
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

  function appendRelatedLinks(parent, item) {
    const links = [];
    for (const report of item.related_items || []) {
      const verb = report.path.startsWith("/deliveries/") ? "Read delivery" : "Read report";
      const link = make("a", item.related_items.length === 1 ? verb : report.title);
      link.href = base + report.path;
      link.title = report.title;
      link.setAttribute("aria-label", verb + ": " + report.title);
      links.push(link);
    }
    for (const ask of item.open_asks || []) {
      const link = make("a", item.open_asks.length === 1 ? "Open ask" : ask.title);
      link.href = base + "/?mode=all#ask-" + ask.id;
      link.title = ask.title;
      link.setAttribute("aria-label", "Open ask: " + ask.title);
      links.push(link);
    }
    if (!links.length) return;
    const line = make("p", null, "related-links");
    for (const link of links) {
      link.target = "_top";
      if (line.childNodes.length) line.append(" · ");
      line.append(link);
    }
    parent.append(line);
  }

  // Build one ask row. `changed(message)` is called after Ribbon Field accepts a resolution or a snooze.
  function createAskRow(ask, {changed, publicUrl, within, currentPath, defaultOpen = false}) {
    const state = draft(ask.id), item = make("li", null, "row ask");
    if (defaultOpen && !state.open) state.open = true;
    item.dataset.key = "ask-" + ask.id; item.dataset.kind = "ask"; item.dataset.state = ask.blocking ? "blocking" : "waiting";
    const marker = make("span", null, "marker"); marker.setAttribute("aria-hidden", "true"); marker.append(createChevron());
    const main = make("div", null, "row-main"), toggle = make("button", null, "ask-toggle");
    const sourceText = within !== "operation" ? (ask.thread_title || ask.project_label || "") : "";
    const ageStamp = reviewAge(ask.created_at);
    const aside = make("span", null, "row-aside"); if (ageStamp) aside.append(ageStamp);
    toggle.type = "button"; toggle.append(make("span", listTitle(ask.title), "row-title"));
    const meta = make("p", null, "row-meta"); meta.append(createReviewMetadata(ask, {ask: true}));
    appendReviewContext(meta, ask.created_at, sourceText);
    toggle.setAttribute("aria-label", `${ask.title} · ${meta.textContent}`);
    // The age stays beside the first title line; metadata has the full row width.
    const body = make("div", null, "ask-detail"); body.id = `ask-${ask.id}-detail`;
    toggle.setAttribute("aria-controls", body.id);
    main.append(toggle, meta, aside);
    item.append(marker, main);
    if (within === "operation") {
      const jump = make("a", "Open ask");
      jump.href = base + "/?mode=all#ask-" + ask.id;
      jump.target = "_top";
      meta.prepend(jump, " · ");
    }
    appendRelatedLinks(main, {...ask, related_items: ask.related_items?.filter(item => item.path !== currentPath)});
    main.append(body);


    async function resolve(payload, action) {
      if (state.busy) return;
      state.busy = true; state.error = ""; draw();
      try {
        if (connection && connection.state === "local") {
          await request("/api/ask-resolution", {id: ask.id, body: payload, snooze: payload.until !== undefined});
        } else {
          await ribbonRequest(payload.until === undefined ? `/api/browser/asks/${ask.id}` : `/api/browser/asks/${ask.id}/snooze`, payload);
        }
        drafts.delete(ask.id);
        measure({type: "ask_resolution", view: "review", item_kind: "ask", item: String(ask.id), action});
        changed(`${OUTCOMES[action] || "Resolved"}. Ribbon Field ${action === "snoozed" ? "will show it again later" : "has told the agent"}.`, ask.id);
      } catch (error) { state.busy = false; state.error = error.message; draw(); }
    }

    function controls() {
      const panel = make("div", null, "ask-response");
      const add = (parent, label, handler, className) => {
        const button = make("button", label, className || ""); button.type = "button"; button.disabled = state.busy; button.onclick = handler;
        parent.append(button); return button;
      };
      let sendButton = null;
      const updateAvailability = () => {
        if (sendButton) sendButton.disabled = state.busy || (!state.option && !state.text.trim());
      };
      const decision = (ask.resolutions || []).includes("answered"), options = ask.options || [];
      if (decision && options.length) panel.append(createChoices(`ask-${ask.id}-choice`, "Choices", options.map(option => ({value: option, label: option})),
        state.option, state.busy, option => { state.option = option; updateAvailability(); }));
      const field = createLine("ask-note", state.text, !decision ? "Note for the agent" : options.length ? "Other answer or note" : "Your answer",
        decision ? "Your answer or a note" : "Note for the agent", 8000, text => { state.text = text; updateAvailability(); });
      field.disabled = state.busy;
      const composer = make("div", null, "ask-composer"), footer = make("div", null, "ask-composer-footer");
      composer.append(field, footer);
      panel.append(composer);
      const buttons = make("div", null, "ask-buttons"), note = () => (state.text.trim() ? {note: state.text.trim()} : {});
      // Send resolves the chosen option or written answer. It is unavailable until one exists.
      const answer = () => {
        if (state.option) resolve({resolution: "answered", option: state.option, ...note()}, "answered");
        else if (state.text.trim()) resolve({resolution: "answered", answer: state.text.trim()}, "answered");
        else (panel.querySelector(".choice input") || field).focus();
      };
      let primary = "primary";
      for (const resolution of ask.resolutions || []) {
        if (resolution === "dismissed") continue;
        if (resolution === "answered") sendButton = add(buttons, LABELS.answered, answer, primary);
        else add(buttons, LABELS[resolution] || resolution.replace(/_/g, " "), () => resolve({resolution, ...note()}, resolution), primary);
        primary = "secondary";
      }
      // A reply sends his own words to the asking conversation and leaves the ask open: for when no offered answer fits.
      const reply = async () => {
        const text = state.text.trim();
        if (!text) { field.focus(); return; }
        if (state.busy) return;
        state.busy = true; state.error = ""; draw();
        try {
          if (connection && connection.state === "local") await request("/api/ask-reply", {id: ask.id, text});
          else await queueMessage(ask.session_id,
            {message: replyMessage(ask, text), requestId: "review-page-reply-" + crypto.randomUUID()});
          state.text = ""; state.option = undefined; state.busy = false;
          await measure({type: "ask_resolution", view: "review", item_kind: "ask", item: String(ask.id), action: "replied"});
          ask.replied_at = new Date().toISOString();
          draw();
          changed("Replied in the conversation. The ask stays open until the agent acts.", null);
        } catch (error) { state.busy = false; state.error = error.message; draw(); }
      };
      const replyButton = add(footer, "Reply without resolving", reply, "quiet");
      updateAvailability();
      replyButton.title = "Send your words to the agent's conversation and keep the ask open";
      const later = make("details", null, "ask-snooze"), menu = make("div", null, "ask-snooze-choices");
      const snooze = make("summary", "Snooze"); snooze.append(createChevron());
      later.append(snooze, menu);
      for (const [label, until] of snoozeChoices()) add(menu, label, () => resolve({until: Math.floor(until / 1000)}, "snoozed"), "quiet");
      const utilities = make("div", null, "ask-utilities");
      utilities.append(later);
      if ((ask.resolutions || []).includes("dismissed")) add(utilities, "Dismiss", () => resolve({resolution: "dismissed", ...note()}, "dismissed"), "quiet");
      buttons.append(utilities);
      panel.append(buttons);
      requestAnimationFrame(() => {
        if (!buttons.isConnected || !buttons.closest(".triage-ask-mount")) return;
        stripObserver?.disconnect();
        stripObserver = new ResizeObserver(() => {
          if (!buttons.isConnected) { stripObserver.disconnect(); return; }
          document.getElementById("review-root")?.style.setProperty("--phone-ask-clearance", `${buttons.getBoundingClientRect().height}px`);
        });
        stripObserver.observe(buttons);
      });
      return panel;
    }
    // What answering enables, and the place where the work is done, stay beside the controls.
    function lead() {
      const externalLink = /^https?:\/\//.test(ask.link || "") && !Object.hasOwn(ask.references || {}, ask.link);
      if (!ask.unblocks && !externalLink) return null;
      const line = make("p", null, "ask-lead");
      if (ask.unblocks) linked(line, "Unblocks: " + ask.unblocks, publicUrl);
      if (externalLink) {
        const where = linkTo(make("a", ask.link), ask.link, publicUrl); where.title = ask.link;
        if (ask.unblocks) line.append(" ");
        line.append(where);
      }
      return line;
    }
    // The conversation itself is one step away for anything the controls here do not cover.
    const discuss = () => {
      const link = make("a", "Open conversation ↗", "quiet-link conversation-link"); link.href = ask.thread_link;
      link.title = "Open this conversation in Ribbon Field";
      return link;
    };
    function unavailable() {
      const note = make("p", null, "ask-unavailable");
      if (connection.state === "unpaired") {
        const pair = make("a", "Open Ribbon Field"); pair.href = "/";
        const local = make("a", "http://127.0.0.1:8766/"); local.href = "http://127.0.0.1:8766/";
        note.append("This browser is not paired with Ribbon Field, so an answer cannot be sent from this address. On the Mac itself, answer at ", local,
                    " with no pairing. On another device, create a pairing link in Ribbon Field on your Mac, or answer there. ", pair);
      } else if (publicUrl && !location.href.startsWith(publicUrl)) {
        const address = make("a", publicUrl + "/"); address.href = publicUrl + "/";
        note.append("Answers are sent through Ribbon Field's tailnet address. Open this page at ", address, " to answer here, or answer in Ribbon Field.");
      } else note.append("Ribbon Field is not reachable at this address, so answer this ask in Ribbon Field.");
      note.append(" ", discuss());                  // the conversation is always one step away, also when nothing can be sent from here
      return note;
    }
    function draw() {
      item.dataset.open = String(state.open); toggle.setAttribute("aria-expanded", String(state.open));
      body.hidden = !state.open;
      main.querySelector(".ask-header-meta")?.remove();
      if (state.open) {
        const header = make("div", null, "ask-header-meta");
        header.append(meta, discuss()); toggle.after(header);
      } else { toggle.after(meta); }
      if (item.isConnected) fitTitles(item);             // an open ask shows its whole title
      if (!state.open) { body.replaceChildren(); return; }
      // Show the entire question and context before asking the owner to respond.
      const content = [lead()].filter(Boolean);
      if (ask.detail) content.push(prose(ask.detail, "ask-text", publicUrl));
      if (ask.context) content.push(prose(ask.context, "ask-text ask-context", publicUrl, ask.references));
      content.push(!connection ? make("p", "Checking Ribbon Field…", "note") : ["ready", "local"].includes(connection.state) ? controls() : unavailable());
      if (state.error) { const alert = make("p", state.error, "failure"); alert.setAttribute("role", "alert"); content.push(alert); }
      if (ask.replied_at) content.push(make("p", `You replied in the conversation ${elapsed(ask.replied_at)}. The ask stays open until the agent acts.`, "note ask-replied"));
      const focused = body.contains(document.activeElement) && document.activeElement.className;
      body.replaceChildren(...content);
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
  const editing = () => [...drafts.values()].some(state => state.busy) || Boolean(document.activeElement?.closest?.(".ask-detail"));
  // The same way to Ribbon Field serves messages about a selection (selection_messages.js).
  window.StatusAsks = {appendRelatedLinks, createAskRow, editing, ribbonField: {connect, queueMessage, local: LOCAL}};
})();
