"use strict";
(() => {
  const {make, time, moment, shortDate, discussLink, createChoices, createLine, createSnooze, request, measure, localizeTimes, sendItemMessage} = window.StatusControls;
  const configuration = JSON.parse(document.getElementById("status-configuration").textContent);
  localizeTimes();
  for (const button of document.querySelectorAll(".copy-path")) button.onclick = async () => {
    try { await navigator.clipboard.writeText(button.dataset.path); button.textContent = "Copied"; }
    catch { button.textContent = "Select the path to copy"; }
  };
  const history = document.querySelector(".version-history");
  document.addEventListener("click", event => { if (history?.open && !history.contains(event.target)) history.open = false; });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && history?.open) { history.open = false; history.querySelector("summary").focus(); } });
  if (!configuration.delivery) return;
  // `delivery` is the version this page shows. Responses belong to the whole delivery and name the version they were given on.
  let delivery = configuration.delivery, noteText = "", busy = false, failed = "";
  let proposal = null, proposalReady = false, proposalTimer = null;
  const CONFIRM_DELAY = 600;             // a proposal that has just appeared cannot be confirmed by a click already under way
  const panel = document.getElementById("delivery-response");
  // The recommendation leads the choices and starts chosen; the agent's other options follow it.
  const RECOMMENDED = "recommended_default", CUSTOM_CHOICE = "__custom__", options = delivery.decision?.options || [];
  const choices = [...(delivery.recommended_default ? [{value: RECOMMENDED, label: delivery.recommended_default, tag: "Recommended"}] : []),
                   ...options.map(option => ({value: option, label: option}))];
  const displayChoices = choices.length ? [...choices, {value: CUSTOM_CHOICE, label: "Custom response"}] : [];
  let chosen = delivery.recommended_default ? RECOMMENDED : (choices[0]?.value || null);

  async function respond(action, choice, proposedNote, snoozeUntil) {
    if (busy) return;
    busy = true; failed = ""; render();
    try {
      const note = action === "discuss" || action === "reopen" ? undefined : proposedNote || noteText.trim() || undefined;
      delivery = await request("/api/delivery-response", {
        id: delivery.id, action,
        ...(choice ? {choice} : {}),
        ...(note ? {note} : {}),
        ...(snoozeUntil ? {snooze_until: snoozeUntil} : {}),
      });
      if (["accept", "answer", "absorb", "later", "snooze", "dismiss", "hold"].includes(action)) { noteText = ""; proposal = null; }
    } catch (error) { failed = error.message + " Your note is still here."; }
    finally { busy = false; render(); }
  }

  // The embedded document may propose a response. It is shown here, in the page's own words, and recorded only by Confirm.
  function propose({action, choice, note}) {
    if (!delivery.latest) return false;
    if (action === "accept") {
      choice = choice === undefined ? RECOMMENDED : choice;
      if (choice === RECOMMENDED ? !delivery.recommended_default : !options.includes(choice)) return false;
    } else if (choice !== undefined) return false;
    const next = {action, choice: action === "accept" ? choice : undefined, note: typeof note === "string" && note.trim() ? note.trim() : undefined};
    if (proposal && JSON.stringify(proposal) === JSON.stringify(next)) return false;
    proposal = next; proposalReady = false;
    clearTimeout(proposalTimer);
    proposalTimer = setTimeout(() => { proposalReady = true; render(); }, CONFIRM_DELAY);
    render();
    return true;
  }
  window.StatusDelivery = {propose};

  function proposalBlock() {
    const block = make("div", null, "response-proposal"), buttons = make("div", null, "response-buttons"), quiet = make("div", null, "response-quiet");
    const what = proposal.action === "dismiss" ? "dismiss this delivery"
      : proposal.choice === RECOMMENDED ? "accept the recommended default" : `accept \u201c${proposal.choice}\u201d`;
    block.append(make("p", `The document proposes: ${what}.`));
    if (proposal.note) block.append(make("p", "With the note: " + proposal.note, "note text"));
    const confirm = make("button", "Confirm"), ignore = make("button", "Ignore", "quiet");
    confirm.type = ignore.type = "button"; confirm.disabled = busy || !proposalReady; ignore.disabled = busy;
    confirm.onclick = () => respond(proposal.action, proposal.choice, proposal.note);
    ignore.onclick = () => { proposal = null; render(); };
    quiet.append(ignore); buttons.append(confirm, quiet);
    block.append(buttons);
    return block;
  }

  async function sendAndHold() {
    if (busy) return;
    const trimmed = noteText.trim();
    if (!trimmed) {
      panel.querySelector(".response-note")?.focus();
      failed = "Write what you want changed in the note box, then click Send & Hold.";
      render();
      return;
    }
    const threadMatch = typeof delivery.thread === "string" && delivery.thread.match(/^agentcoord:\/\/thread\/([A-Za-z0-9_-]{1,128})$/);
    if (!threadMatch) {
      failed = "This delivery has no linked Ribbon Field conversation.";
      render();
      return;
    }
    busy = true; failed = ""; render();
    try {
      await sendItemMessage({
        kind: "delivery",
        id: delivery.id,
        session: threadMatch[1],
        label: `your delivery "${delivery.title}"`,
        text: trimmed,
      });
      delivery = await request("/api/delivery-response", {id: delivery.id, action: "hold", note: trimmed});
      noteText = ""; proposal = null;
    } catch (error) {
      failed = error.message + " Your note is still here.";
    } finally {
      busy = false; render();
    }
  }

  async function answerWithText() {
    if (busy) return;
    const trimmed = noteText.trim();
    if (!trimmed) {
      panel.querySelector(".response-note")?.focus();
      return;
    }
    busy = true; failed = ""; render();
    try {
      delivery = await request("/api/delivery-response", {id: delivery.id, action: "answer", note: trimmed});
      const threadMatch = typeof delivery.thread === "string" && delivery.thread.match(/^agentcoord:\/\/thread\/([A-Za-z0-9_-]{1,128})$/);
      if (threadMatch) {
        await sendItemMessage({
          kind: "delivery",
          id: delivery.id,
          session: threadMatch[1],
          label: `your delivery "${delivery.title}"`,
          text: trimmed,
          mode: "answer",
        }).catch(() => {});
      }
      noteText = ""; proposal = null;
    } catch (error) {
      failed = error.message + " Your note is still here.";
    } finally {
      busy = false; render();
    }
  }

  function outcomeMeta(response) {
    if (response.type === "accepted") return {label: "Accepted", className: "outcome-accepted", verb: "accepted"};
    if (response.type === "answered") return {label: "Answered", className: "outcome-accepted", verb: "answered"};
    if (response.type === "absorbed") return {label: "Absorbed", className: "outcome-accepted", verb: "marked absorbed"};
    if (response.type === "waiting") return {label: "Waiting on agent", className: "outcome-quiet", verb: "sent back for changes on"};
    if (response.type === "later") return {label: "Saved for later", className: "outcome-quiet", verb: "moved to Later"};
    if (response.type === "snoozed") return {label: `Snoozed until ${shortDate(response.snooze_until)}`, className: "outcome-quiet", verb: "snoozed"};
    return {label: "Dismissed", className: "outcome-dismissed", verb: "dismissed"};
  }

  function render() {
    const response = delivery.response, content = [], quiet = make("div", null, "response-quiet");
    const add = (parent, label, handler, className) => { const button = make("button", label, className || ""); button.type = "button"; button.disabled = busy; button.onclick = handler; parent.append(button); };
    const typing = panel.contains(document.activeElement) && document.activeElement.classList.contains("response-note");
    const recommendation = document.querySelector(".recommendation");            // shown as the first choice while the delivery is open
    const acceptedDefault = response && response.type === "accepted" && response.choice === RECOMMENDED && response.version === delivery.id;
    if (recommendation) recommendation.hidden = Boolean(acceptedDefault || (!response && delivery.latest && choices.length >= 1));     // said once
    if (response) {
      const outcome = make("div", null, "response-outcome"), line = make("p");
      const meta = outcomeMeta(response);
      const accepted = response.type === "accepted";
      const when = make("time", moment(response.at)); when.dateTime = response.at; when.title = time(response.at);
      line.append(make("span", meta.label, meta.className), " ", when,
        accepted ? `: ${response.choice === RECOMMENDED ? delivery.recommended_default || "the recommended default" : response.choice}` : "");
      outcome.append(line);
      if (response.version !== delivery.id) {              // what the response refers to stays beside it, ahead of the action that changes it
        const given = delivery.response_version_number ? `version ${delivery.response_version_number}` : "an earlier version";
        outcome.append(make("p", `You ${meta.verb} ${given}; this is version ${delivery.number}.`, "response-version"));
      }
      if (delivery.latest) {
        if (response.type === "later" || response.type === "snoozed" || response.type === "waiting") add(quiet, "Absorb", () => respond("absorb"), "quiet");
        add(quiet, "Reopen", () => respond("reopen"), "quiet");
      }
      outcome.append(quiet); content.push(outcome);
      if (response.note) content.push(make("p", (response.type === "answered" ? "Your response: " : "Your note: ") + response.note, "note text"));
    } else if (delivery.latest) {
      const isCustom = val => !choices.length || !val || val === CUSTOM_CHOICE;
      const placeholderFor = val => isCustom(val)
        ? "Write your response to resolve this"
        : (delivery.thread ? "Note or changes for the agent" : "Note for the agent");
      let field = null, primaryBtn = null;
      const syncControls = () => {
        const custom = isCustom(chosen);
        const hasText = Boolean(noteText.trim());
        if (field) field.placeholder = placeholderFor(chosen);
        if (primaryBtn) {
          primaryBtn.textContent = custom ? "Send" : "Approve";
          primaryBtn.disabled = busy || (custom && !hasText);
        }
      };
      if (displayChoices.length) {
        content.push(createChoices("delivery-choice", "Choices", displayChoices, chosen, busy, value => {
          chosen = value;
          syncControls();
          if (isCustom(value)) field?.focus();
        }));
      }
      field = createLine("response-note", noteText, placeholderFor(chosen), "Note for the agent", 4000, text => {
        noteText = text;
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
      const buttons = make("div", null, "response-buttons");
      primaryBtn = make("button", isCustom(chosen) ? "Send" : "Approve", "primary");
      primaryBtn.type = "button";
      primaryBtn.onclick = () => {
        if (isCustom(chosen)) answerWithText();
        else respond("accept", chosen);
      };
      syncControls();
      buttons.append(primaryBtn);
      if (delivery.thread) {
        const holdBtn = make("button", "Send & Hold", "secondary");
        holdBtn.type = "button"; holdBtn.disabled = busy;
        holdBtn.title = "Send your note to the agent in Ribbon Field and hold this item out of Open until updated";
        holdBtn.onclick = sendAndHold;
        buttons.append(holdBtn);
      }
      add(quiet, "Absorb", () => respond("absorb"), "quiet");
      add(quiet, "Later", () => respond("later"), "quiet");
      quiet.append(createSnooze(until => respond("snooze", undefined, undefined, until), busy));
      add(quiet, "Dismiss", () => respond("dismiss"), "quiet");
      buttons.append(quiet); content.push(buttons);
    }
    if (!delivery.latest) content.push(make("p", "Responses are given on the latest version.", "note"));      // the notice above links to it
    if (proposal && delivery.latest) content.push(proposalBlock());
    if (failed) { const alert = make("p", failed, "failure"); alert.setAttribute("role", "alert"); content.push(alert); }
    if (delivery.thread && delivery.latest) {
      const discuss = discussLink(delivery.thread);
      discuss.onclick = () => { request("/api/delivery-response", {id: delivery.id, action: "discuss"}).then(next => { delivery = next; }).catch(() => {}); };
      quiet.append(discuss);
    }
    panel.replaceChildren(...content);
    if (typing) panel.querySelector(".response-note")?.focus();
  }
  render();
  request("/api/delivery-response", {id: delivery.id, action: "read"}).then(next => { if (!busy) { delivery = next; render(); } }).catch(() => {});
  measure({type: "item_open", view: "delivery", item_kind: "delivery", item: delivery.id});
  addEventListener("beforeunload", event => { if (noteText.trim()) { event.preventDefault(); event.returnValue = ""; } });
})();
