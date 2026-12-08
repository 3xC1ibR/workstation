"use strict";
// Navigation for a report served by the Status service: version history, unified triage, and the operation's asks.
(() => {
  const {make, reviewButton, shortDate, discussLink, createChoices, createLine, createSnooze, request, measure, localizeTimes, sendItemMessage} = window.StatusControls;
  const configuration = JSON.parse(document.getElementById("status-configuration").textContent);
  localizeTimes();
  measure({type: "item_open", view: "operation", item_kind: "operation", item: configuration.report});

  const triageBar = document.getElementById("operation-triage");
  let triage = configuration.triage || (configuration.dismissed ? {type: "dismissed"} : null);
  let busy = false, triageError = "", decisionNote = "";

  const CUSTOM_CHOICE = "__custom__";

  function triageLabel(record) {
    if (!record) return "";
    if (record.type === "accepted") {
      const detail = record.choice && record.choice !== "recommended_default" ? `: ${record.choice}` : "";
      return "Accepted" + detail;
    }
    if (record.type === "answered") return "Answered";
    if (record.type === "absorbed") return "Done";
    if (record.type === "waiting") return "Waiting on agent";
    if (record.type === "later") return "Saved for later";
    if (record.type === "snoozed") return `Snoozed until ${shortDate(record.snooze_until)}`;
    return "Dismissed";
  }

  async function applyTriage(action, extra = {}) {
    if (busy) return;
    busy = true; triageError = ""; renderTriage(); renderDecisionPanel();
    try {
      const note = extra.note !== undefined ? extra.note : (decisionNote.trim() || undefined);
      const updated = await request("/api/operation-triage", {
        id: configuration.report,
        action,
        ...(extra.choice ? {choice: extra.choice} : {}),
        ...(extra.snooze_until ? {snooze_until: extra.snooze_until} : {}),
        ...(note && action !== "reopen" ? {note} : {}),
      });
      triage = updated.triage || null;
      if (action !== "reopen") decisionNote = "";
    } catch (error) {
      triageError = error.message;
    } finally {
      busy = false; renderTriage(); renderDecisionPanel();
    }
  }

  async function sendAndHoldOperation() {
    if (busy) return;
    const trimmed = decisionNote.trim();
    if (!trimmed) {
      document.querySelector(".operation-decision-controls .response-note")?.focus();
      triageError = "Write what you want changed in the note box, then click Send & Hold.";
      renderDecisionPanel();
      return;
    }
    const conv = configuration.conversation;
    if (!conv?.session) {
      triageError = "This operation report has no linked Ribbon Field conversation.";
      renderDecisionPanel();
      return;
    }
    busy = true; triageError = ""; renderTriage(); renderDecisionPanel();
    try {
      await sendItemMessage({
        kind: "report",
        id: configuration.report,
        session: conv.session,
        label: `your report "${conv.title}" (version ${conv.version})`,
        text: trimmed,
      });
      const updated = await request("/api/operation-triage", {id: configuration.report, action: "hold", note: trimmed});
      triage = updated.triage || null;
      decisionNote = "";
    } catch (error) {
      triageError = error.message + " Your note is still here.";
    } finally {
      busy = false; renderTriage(); renderDecisionPanel();
    }
  }

  async function answerOperationWithText() {
    if (busy) return;
    const trimmed = decisionNote.trim();
    if (!trimmed) {
      document.querySelector(".operation-decision-controls .response-note")?.focus();
      return;
    }
    busy = true; triageError = ""; renderTriage(); renderDecisionPanel();
    try {
      const updated = await request("/api/operation-triage", {id: configuration.report, action: "answer", note: trimmed});
      const conv = configuration.conversation;
      if (conv?.session) {
        await sendItemMessage({
          kind: "report",
          id: configuration.report,
          session: conv.session,
          label: `your report "${conv.title}" (version ${conv.version})`,
          text: trimmed,
          mode: "answer",
        }).catch(() => {});
      }
      triage = updated.triage || null;
      decisionNote = "";
    } catch (error) {
      triageError = error.message + " Your note is still here.";
    } finally {
      busy = false; renderTriage(); renderDecisionPanel();
    }
  }

  const primaryDecision = configuration.primary_decision;
  const decisionOptions = (() => {
    if (!primaryDecision) return [];
    const opts = primaryDecision.options || [];
    if (!opts.length && primaryDecision.recommendation) {
      return [{value: "recommended_default", label: primaryDecision.recommendation, tag: "Recommended"}];
    }
    const hasRecOpt = opts.some(o => o.recommended);
    const built = opts.map(o => ({
      value: o.recommended ? "recommended_default" : o.label,
      label: o.label + (o.summary ? ` — ${o.summary}` : ""),
      rawLabel: o.label,
      tag: o.recommended ? "Recommended" : undefined,
    }));
    if (!hasRecOpt && primaryDecision.recommendation) {
      built.unshift({value: "recommended_default", label: primaryDecision.recommendation, tag: "Recommended"});
    }
    return built;
  })();
  const displayDecisionOptions = decisionOptions.length ? [...decisionOptions, {value: CUSTOM_CHOICE, label: "Custom response"}] : [];
  let chosenDecision = decisionOptions.find(o => o.value === "recommended_default")?.value || decisionOptions[0]?.value || null;

  function renderDecisionPanel() {
    const firstItem = document.querySelector("#operation-decisions li[data-decision-item]");
    const mount = firstItem?.querySelector(".operation-decision-controls");
    if (!mount || !configuration.latest || !primaryDecision) return;
    // Hide the static <ul> options list once interactive radio controls take over on the latest version.
    const staticList = firstItem.querySelector(".decision-options");
    if (staticList) staticList.hidden = true;
    const typing = mount.contains(document.activeElement) && document.activeElement.classList.contains("response-note");
    const content = [];
    if (triage) {
      const outcome = make("div", null, "response-outcome");
      const cls = ["accepted", "answered", "absorbed"].includes(triage.type) ? "outcome-accepted" : "outcome-quiet";
      const line = make("p");
      line.append(make("span", triageLabel(triage), cls));
      outcome.append(line);
      if (triage.note) outcome.append(make("p", (triage.type === "answered" ? "Your response: " : "Your note: ") + triage.note, "note text"));
      const quiet = make("div", null, "response-quiet");
      if (["later", "snoozed", "waiting"].includes(triage.type)) {
        const done = reviewButton("Mark done", "quiet");
        done.disabled = busy; done.onclick = () => applyTriage("absorb");
        quiet.append(done);
      }
      const reop = make("button", "Reopen", "quiet"); reop.type = "button"; reop.disabled = busy; reop.onclick = () => applyTriage("reopen");
      quiet.append(reop);
      outcome.append(quiet);
      content.push(outcome);
    } else {
      const isCustom = val => !decisionOptions.length || !val || val === CUSTOM_CHOICE;
      const placeholderFor = val => isCustom(val)
        ? "Write your response to resolve this"
        : (configuration.conversation?.session ? "Note or changes for the agent" : "Note for the agent");
      let field = null, primaryBtn = null;
      const syncControls = () => {
        const custom = isCustom(chosenDecision);
        const hasText = Boolean(decisionNote.trim());
        if (field) field.placeholder = placeholderFor(chosenDecision);
        if (primaryBtn) {
          primaryBtn.textContent = custom ? "Send" : "Approve";
          primaryBtn.disabled = busy || (custom && !hasText);
        }
      };
      if (displayDecisionOptions.length) {
        content.push(createChoices("operation-decision-choice", "Decision choices", displayDecisionOptions, chosenDecision, busy, val => {
          chosenDecision = val;
          syncControls();
          if (isCustom(val)) field?.focus();
        }));
      }
      field = createLine("response-note", decisionNote, placeholderFor(chosenDecision), "Note for the agent", 4000, text => {
        decisionNote = text;
        syncControls();
      });
      field.disabled = busy;
      field.addEventListener("keydown", event => {
        if (event.key === "Enter" && (event.metaKey || event.ctrlKey) && primaryBtn && !primaryBtn.disabled) {
          event.preventDefault();
          primaryBtn.click();
        }
      });
      content.push(field);
      const buttons = make("div", null, "response-buttons"), quiet = make("div", null, "response-quiet");
      primaryBtn = make("button", isCustom(chosenDecision) ? "Send" : "Approve", "primary");
      primaryBtn.type = "button";
      primaryBtn.onclick = () => {
        if (isCustom(chosenDecision)) {
          answerOperationWithText();
          return;
        }
        const selected = decisionOptions.find(o => o.value === chosenDecision);
        const apiChoice = chosenDecision === "recommended_default" ? "recommended_default" : (selected?.rawLabel || chosenDecision);
        applyTriage("accept", {choice: apiChoice});
      };
      syncControls();
      buttons.append(primaryBtn);
      if (configuration.conversation?.session) {
        const holdBtn = make("button", "Send & Hold", "secondary");
        holdBtn.type = "button"; holdBtn.disabled = busy;
        holdBtn.title = "Send your note to the agent in Ribbon Field and hold this report out of Open until updated";
        holdBtn.onclick = sendAndHoldOperation;
        buttons.append(holdBtn);
      }
      const addQuiet = (label, fn) => { const b = reviewButton(label, "quiet"); b.disabled = busy; b.onclick = fn; quiet.append(b); };
      addQuiet("Mark done", () => applyTriage("absorb"));
      addQuiet("Later", () => applyTriage("later"));
      quiet.append(createSnooze(until => applyTriage("snooze", {snooze_until: until}), busy));
      addQuiet("Dismiss", () => applyTriage("dismiss"));
      if (configuration.conversation?.link) quiet.append(discussLink(configuration.conversation.link));
      buttons.append(quiet);
      content.push(buttons);
    }
    if (triageError) {
      const err = make("p", triageError, "failure");
      err.setAttribute("role", "alert");
      content.push(err);
    }
    mount.replaceChildren(...content);
    if (typing) mount.querySelector(".response-note")?.focus();
  }

  function renderTriage() {
    if (!triageBar || !configuration.latest) return;
    triageBar.hidden = false;
    const nodes = [];
    const add = (label, handler, title) => {
      const button = reviewButton(label, "quiet");
      button.disabled = busy;
      if (title) button.title = title;
      button.onclick = handler;
      nodes.push(button);
    };
    if (triage) {
      const cls = ["accepted", "answered", "absorbed"].includes(triage.type) ? "outcome-accepted" : "triage-status";
      const status = make("span", triageLabel(triage), cls);
      nodes.push(status);
      if (triage.type === "later" || triage.type === "snoozed" || triage.type === "waiting") {
        add("Mark done", () => applyTriage("absorb"));
      }
      add("Reopen", () => applyTriage("reopen"), "Return this operation to Open");
    } else {
      add("Mark done", () => applyTriage("absorb"));
      add("Later", () => applyTriage("later"), "Move to Later reading list");
      nodes.push(createSnooze(until => applyTriage("snooze", {snooze_until: until}), busy));
      add("Dismiss", () => applyTriage("dismiss"));
    }
    if (triageError && !primaryDecision) nodes.push(make("span", triageError, "failure-text"));
    triageBar.replaceChildren(...nodes);
  }
  renderTriage();
  renderDecisionPanel();

  const history = document.querySelector(".version-history");
  document.addEventListener("click", event => { if (history?.open && !history.contains(event.target)) history.open = false; });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && history?.open) { history.open = false; history.querySelector("summary").focus(); } });
  const section = document.getElementById("operation-asks");
  function showAsks(fresh = false) {
    return request("/api/operations/" + configuration.operation + (fresh ? "?fresh=asks" : "")).then(({asks, public_url}) => {
      const related = [...asks.asks, ...(asks.history || [])];
      section.hidden = !asks.available || !related.length;
      if (section.hidden) return;
      // Open asks are current work and stand as rows; closed asks are history and fold behind one control.
      const open = related.filter(ask => !ask.status || ask.status === "open"), closed = related.filter(ask => !open.includes(ask));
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
          const row = make("li"), link = make("a", ask.title);
          link.href = ask.thread_link;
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
