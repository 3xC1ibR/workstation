"use strict";
// User amendments to a version's change plans: include or skip a proposed change, amend its target or
// proposed state, attach a note for the agent, or add a change. Amendments autosave to the service and
// accompany the user's next Approve, Done or Reply response. Earlier versions render saved amendments read-only.
(() => {
  const configuration = JSON.parse(document.getElementById("status-configuration")?.textContent || "{}");
  const connection = configuration.plan_edits;
  const controls = window.StatusControls;
  if (!connection || !controls) return;
  const {make, request} = controls;
  // Each kind of change is a plain noun, so it never reads as a command or shares a word with a control.
  const KINDS = {add: "Addition", modify: "Update", replace: "Replacement", remove: "Removal", unchanged: "No change"};
  const KIND_PLURALS = {add: "additions", modify: "updates", replace: "replacements", remove: "removals"};
  const PAIRED_LIMIT = 28;            // reference values this short stand side by side in an edit form

  let record = connection.record || {revision: 0, plans: {}};
  let edits = structuredClone(record.plans || {});
  let saving = null, queued = false, conflict = false, failed = "";
  let removal = null;                  // {plan, change, position}: the added change last removed, until the next edit
  const openDetails = new Set();       // disclosures the user opened, as "location:index:part", kept across redraws

  const textOf = (row, selector) => row.querySelector(selector)?.textContent ?? null;

  // Read the server-rendered plans once and upgrade each into the editable checklist.
  const plans = [...document.querySelectorAll(".plan-diff[data-plan]")].map((element, position) => {
    const list = element.querySelector(":scope > .plan-rows");
    const rows = [...(list?.querySelectorAll(":scope > li[data-row]") || [])].map(row => ({
      element: row,
      index: row.dataset.row,
      action: row.dataset.action,
      target: row.querySelector(".plan-target strong")?.textContent || "",
      scope: textOf(row, ".plan-scope"),
      owner: textOf(row, ".plan-owner"),
      current: textOf(row, ".plan-state-current dd"),
      proposed: textOf(row, ".plan-state-proposed dd"),
      effect: textOf(row, ".plan-state-effect dd"),
    }));
    const owner = textOf(element, ":scope > .plan-counts .plan-owner");
    // A plan that proposes one kind of change names it once, in its header, instead of on every row.
    const kinds = new Set(rows.map(row => row.action).filter(action => action !== "unchanged"));
    const kind = kinds.size === 1 ? [...kinds][0] : null;
    element.dataset.enhanced = "true";
    element.querySelector(":scope > .plan-counts")?.remove();
    const ledger = make("div", null, "plan-ledger");
    if (connection.editable) ledger.classList.add("plan-ledger--editable");
    const bar = make("div", null, "plan-bar");
    const footer = make("div", null, "plan-footer");
    const status = make("p", null, "plan-save-status");
    status.setAttribute("role", "status");
    list.before(ledger);
    ledger.append(bar, list, footer);
    footer.append(status);
    return {element, position, location: element.dataset.plan, owner, kind, ledger, bar, list, footer, status, rows};
  });
  if (!plans.length) return;

  let activePlan = plans.at(-1);

  // Provide a quiet footer Feedback link on narrow viewports where the floating widget is suppressed over plans.
  const mainElement = document.querySelector("main");
  if (mainElement && !mainElement.querySelector(".plan-feedback-foot")) {
    const foot = make("p", null, "plan-feedback-foot");
    const link = make("a", "Feedback", "quiet-link");
    link.href = new URL("/feedback?application=status", document.querySelector('script[data-application="status"][src$="/sdk/feedback.js"]')?.src || location.origin).href;
    link.target = "_blank";
    link.rel = "noopener";
    link.addEventListener("click", () => {
      const address = window.PersonalAppFeedback?.url?.();
      if (address) link.href = address;
    });
    foot.append(link);
    mainElement.append(foot);
  }

  const planEdit = location => (edits[location] ||= {rows: {}, added: []});
  const rowEdit = (location, index) => edits[location]?.rows?.[index] || {};
  const newIdentifier = () => Math.random().toString(36).slice(2, 10);
  const plural = (count, singular, pluralWord = singular + "s") => `${count} ${count === 1 ? singular : pluralWord}`;
  // "By Marshall", "By this agent": an owner that opens with an article reads as a phrase, not a name.
  // "By" is bound to the owner's first word with a no-break space, so a wrapped header never strands "By" at a line end.
  const byline = owner => `By\u00a0${owner.replace(/^(This|The|An?) /, article => article.toLowerCase().replace(" ", "\u00a0"))}`;

  // The response buttons of this item that carry the edits, named as its response panel names them. The edits are
  // stored with that response whether or not a conversation is linked, so the names hold either way.
  function sendingButtons() {
    const item = configuration.delivery ? {...configuration.delivery, kind: "delivery"} : configuration.item;
    if (!item || !controls.responseTarget) return "Approve, Done or Reply";
    const target = controls.responseTarget(item);
    const primary = item.asks ? (target.choices.length ? "Approve" : target.needs.length ? "Done" : null) : null;
    return primary ? `${primary} or Reply` : "Reply";
  }
  const savedCaption = `Saved · Sent with your next ${sendingButtons()}`;

  function prune() {
    for (const [location, edit] of Object.entries(edits)) {
      for (const [index, row] of Object.entries(edit.rows || {})) {
        if (!Object.keys(row).length) delete edit.rows[index];
      }
      if (!Object.keys(edit.rows || {}).length && !(edit.added || []).length) delete edits[location];
    }
  }

  // Serialize save requests one at a time; queue any concurrent edit made while a request is in flight.
  async function save(originPlan = activePlan) {
    activePlan = originPlan || plans.at(-1);
    prune();
    if (saving) { queued = true; return; }
    failed = "";
    drawStatus("Saving…");
    saving = request("/api/plan-edits", {
      kind: connection.kind, id: connection.id, revision: record.revision, plans: edits,
    });
    try {
      const result = await saving;
      record = result.record;
      connection.summary = result.summary;
      conflict = false;
    } catch (error) {
      if (error.status === 409) conflict = true;
      else failed = error.message || "Plan edits could not be saved.";
    } finally {
      saving = null;
    }
    if (queued && !conflict && !failed) { queued = false; return save(activePlan); }
    queued = false;
    drawStatus();
  }

  async function loadSaved() {
    try {
      const result = await request(`/api/plan-edits/${connection.kind}/${connection.id}`);
      record = result.record || {revision: 0, plans: {}};
      edits = structuredClone(record.plans || {});
      connection.summary = result.summary;
      conflict = false;
      failed = "";
      removal = null;
      drawAll();
    } catch (error) {
      failed = error.message;
      drawStatus();
    }
  }

  async function keepMine() {
    try {
      const result = await request(`/api/plan-edits/${connection.kind}/${connection.id}`);
      record = {...record, revision: (result.record || {}).revision || 0};
      conflict = false;
      save(activePlan);
    } catch (error) {
      failed = error.message;
      drawStatus();
    }
  }

  // The header states the outcome in words. Untouched, it reads as the proposal: "7 removals", "6 proposed changes".
  // Once the user skips, edits, notes or adds, it counts what will be carried, the user's added rows included ("5 changes
  // included"), then what the user changed ("2 skipped · 1 edited · 1 added"). The owner every row shares is at its right.
  function drawBar(plan) {
    const edit = edits[plan.location] || {};
    const rowEdits = edit.rows || {};
    const added = (edit.added || []).length;
    let proposed = 0, kept = 0, skipped = 0, unchanged = 0, edited = 0, notes = 0, oneKind = Boolean(plan.kind);
    for (const row of plan.rows) {
      const change = rowEdits[row.index] || {};
      const amended = "target" in change || "proposed" in change;
      if (row.action === "unchanged" && !amended) {
        unchanged += 1;
      } else {
        proposed += 1;
        if (change.included === false) skipped += 1;
        else kept += 1;
        if (row.action === "unchanged") oneKind = false;     // the user proposed a change to a row the agent left alone
      }
      if (amended) edited += 1;
      else if (change.note) notes += 1;
    }
    const kindNoun = oneKind ? [KINDS[plan.kind].toLowerCase(), KIND_PLURALS[plan.kind]] : null;
    const adjusted = skipped || edited || added || notes;
    const included = kept + added;
    let lead;
    if (!adjusted) {
      lead = !proposed ? "No proposed changes" : kindNoun ? plural(proposed, ...kindNoun) : plural(proposed, "proposed change");
    } else {
      const noun = kindNoun && !added ? kindNoun : ["change", "changes"];
      lead = included ? `${plural(included, ...noun)} included` : `No ${noun[1]} included`;
    }
    const detail = [
      skipped && `${skipped} skipped`,
      edited && `${edited} edited`,
      added && `${added} added`,
      notes && plural(notes, "note"),
      unchanged && `${unchanged} unchanged`,
    ].filter(Boolean);
    // One run of text: it stays on one line where it fits and otherwise wraps word by word, separators kept at line ends.
    // The owner stands at the right on wide screens. On phones it trails the run instead ("… · By Marshall"), on every plan,
    // so who proposed a plan never depends on the width of the screen.
    const outcome = make("span", null, "plan-outcome");
    outcome.append(make("span", lead, "plan-tally"), ...detail.map(part => make("span", part, "plan-tally-detail")));
    if (plan.owner) outcome.append(make("span", byline(plan.owner), "plan-by-inline"));
    plan.bar.replaceChildren(outcome);
    if (plan.owner) plan.bar.append(make("span", byline(plan.owner), "plan-by"));
  }

  // A disclosure that keeps its state across redraws: a button with aria-expanded controlling a region.
  function disclosure(key, button, region) {
    const open = openDetails.has(key);
    region.id = `plan-region-${key.replace(/[^a-z0-9]+/gi, "-")}`;
    region.hidden = !open;
    button.type = "button";
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute("aria-controls", region.id);
    button.append(controls.createChevron());
    button.onclick = () => {
      const opening = region.hidden;
      region.hidden = !opening;
      button.setAttribute("aria-expanded", String(opening));
      if (opening) openDetails.add(key);
      else openDetails.delete(key);
    };
  }

  // Labelled values in one list: Now, the proposed state, the user's note, the effect. Each pair is a term and its value.
  function valueList(pairs) {
    const list = make("dl", null, "plan-states");
    for (const [label, value, kind] of pairs) {
      const pair = make("div", null, `plan-state-${kind}`);
      pair.append(make("dt", label), make("dd", value));
      list.append(pair);
    }
    return list;
  }

  function subline(...parts) {
    const line = make("div", null, "plan-subline");
    line.append(...parts.filter(Boolean));
    return line;
  }

  function controlButton(label, name, className, handler) {
    const button = make("button", label, `quiet ${className}`);
    button.type = "button";
    button.setAttribute("aria-label", name);
    button.onclick = handler;
    return button;
  }

  function drawRow(plan, row) {
    const edit = rowEdit(plan.location, row.index);
    const included = edit.included !== false;
    const targetEdited = "target" in edit;
    const proposedEdited = "proposed" in edit;
    const amended = targetEdited || proposedEdited;
    const key = `${plan.location}:${row.index}`;
    const currentTarget = edit.target ?? row.target;

    const element = make("li", null, "plan-row");
    element.dataset.row = row.index;
    element.dataset.action = row.action;
    element.dataset.included = String(included);
    element.dataset.edited = String(amended);
    // Every row whose words the user changed, by an edit or a note, carries the ink edge.
    element.dataset.touched = String(amended || Boolean(edit.note));

    // The decision sits in the left column: checked means the change goes ahead. Unchanged rows propose nothing to
    // include; a skip that an earlier page saved on one stays reversible.
    const check = make("div", null, "plan-check");
    if (connection.editable && (row.action !== "unchanged" || !included)) {
      const toggle = make("label", null, "plan-include");
      const checkbox = make("input");
      checkbox.type = "checkbox";
      checkbox.checked = included;
      checkbox.setAttribute("aria-label", `Include ${currentTarget}`);
      checkbox.onchange = () => {
        const next = planEdit(plan.location).rows[row.index] ||= {};
        if (checkbox.checked) delete next.included;
        else next.included = false;
        removal = null;
        redrawRow(plan, row);
        save(plan);
      };
      toggle.append(checkbox);
      check.append(toggle);
    }

    // The values: the user's version replaces the agent's in place. Every included row states a consequence without a
    // tap; on an edited row it is the agent's estimate for its own proposal, labelled as such, never as the effect of the
    // user's edit. The agent's original proposal waits behind one closed disclosure.
    const pairs = [];
    if (row.current !== null) pairs.push(["Now", row.current, "current"]);
    if (proposedEdited) pairs.push(["Your edit", edit.proposed || "Nothing", "proposed"]);
    else if (row.proposed !== null) pairs.push(["Proposed", row.proposed, "proposed"]);
    if (row.effect !== null) pairs.push([proposedEdited ? "Agent's estimate" : "Effect", row.effect, "effect"]);
    const notePair = edit.note ? ["Your note", edit.note, "note"] : null;
    if (notePair && included) pairs.push(notePair);
    const agentPairs = [];
    if (proposedEdited && row.proposed !== null) agentPairs.push(["Proposed", row.proposed, "proposed"]);

    const header = make("div", null, "plan-target");
    const titleLine = make("div", null, "plan-title-line");
    titleLine.append(make("strong", currentTarget));
    if (targetEdited) titleLine.append(make("span", `Was ${row.target}`, "plan-was"));
    // A skipped row ends the line under its title with Details, which opens its values in place and never changes
    // whether the change is included.
    const hidden = included ? [] : [...pairs, ...agentPairs.map(([, value, kind]) => ["Agent's version", value, kind])];
    let details = null, detailsToggle = null;
    if (hidden.length) {
      detailsToggle = make("button", "Details", "quiet plan-details-toggle");
      details = make("div", null, "plan-details");
      details.append(valueList(hidden));
      disclosure(`${key}:details`, detailsToggle, details);
    }
    header.append(titleLine, subline(
      (!plan.kind || row.action === "unchanged") && make("span", KINDS[row.action] || row.action, "plan-action"),
      row.scope !== null && make("span", row.scope, "plan-context"),
      row.owner !== null && make("span", row.owner, "plan-context"),
      amended && make("span", "Edited", "plan-mark plan-mark--edited"),
      !included && make("span", "Skipped", "plan-mark plan-mark--skipped"),
      detailsToggle,
    ));
    if (connection.editable) {
      const strip = make("div", null, "plan-controls");
      strip.append(controlButton("Edit", `Edit ${currentTarget}`, "plan-edit", () => openRowForm(plan, row)));
      header.append(strip);
    }

    const body = make("div", null, "plan-body");
    body.append(header);
    if (included) {
      if (pairs.length) body.append(valueList(pairs));
      if (agentPairs.length) {
        const agent = make("div", null, "plan-agent");
        const toggle = make("button", "Agent's version", "quiet plan-agent-toggle");
        const region = make("div", null, "plan-agent-region");
        region.append(valueList(agentPairs));
        disclosure(`${key}:agent`, toggle, region);
        agent.append(toggle, region);
        body.append(agent);
      }
    } else {
      if (details) body.append(details);
      // The user's own note stays in view on a skipped row: it is what the agent will read.
      if (notePair) body.append(valueList([notePair]));
    }

    element.append(check, body);
    row.element.replaceWith(element);
    row.element = element;
  }

  function buildAddedRow(plan, change) {
    const element = make("li", null, "plan-row plan-row--yours");
    element.dataset.included = "true";
    element.dataset.edited = "true";
    element.dataset.touched = "true";
    element.dataset.added = change.id;

    const header = make("div", null, "plan-target");
    const titleLine = make("div", null, "plan-title-line");
    titleLine.append(make("strong", change.target));
    header.append(titleLine, subline(make("span", "Added by you", "plan-mark plan-mark--yours")));

    if (connection.editable) {
      const strip = make("div", null, "plan-controls");
      // One tap removes a change the user added; Undo in the footer brings it back.
      const removeButton = controlButton("Remove", `Remove ${change.target}`, "plan-remove", () => {
        const edit = planEdit(plan.location);
        const position = edit.added.findIndex(entry => entry.id === change.id);
        if (position < 0) return;
        edit.added.splice(position, 1);
        removal = {plan, change, position};
        drawPlan(plan);
        drawStatus();
        plan.footer.querySelector(".plan-add")?.focus();
        save(plan);
      });
      const editButton = controlButton("Edit", `Edit ${change.target}`, "plan-edit", () => openAddedForm(plan, element, change));
      strip.append(removeButton, editButton);
      header.append(strip);
    }

    const body = make("div", null, "plan-body");
    body.append(header);
    const pairs = [];
    if (change.proposed) pairs.push(["Proposed", change.proposed, "proposed"]);
    if (change.note) pairs.push(["Your note", change.note, "note"]);
    if (pairs.length) body.append(valueList(pairs));
    element.append(make("div", null, "plan-check"), body);
    return element;
  }

  function unchangedInsertionAnchor(plan) {
    return [...plan.list.querySelectorAll(":scope > li[data-row]")]
      .find(item => item.dataset.action === "unchanged" && item.dataset.edited !== "true") || null;
  }

  function drawPlan(plan) {
    for (const row of plan.rows) drawRow(plan, row);
    plan.list.querySelectorAll(":scope > .plan-row--yours, :scope > .plan-row--form").forEach(node => node.remove());
    const anchor = unchangedInsertionAnchor(plan);
    for (const change of edits[plan.location]?.added || []) {
      const node = buildAddedRow(plan, change);
      if (anchor) plan.list.insertBefore(node, anchor);
      else plan.list.append(node);
    }
    plan.footer.querySelector(":scope > .plan-add")?.remove();
    if (connection.editable) {
      const addButton = make("button", "Add a change", "quiet plan-add");
      addButton.type = "button";
      const plus = make("span", "+ ");
      plus.setAttribute("aria-hidden", "true");
      addButton.prepend(plus);
      addButton.onclick = () => openAddedForm(plan, null, null);
      plan.footer.prepend(addButton);
    }
    drawBar(plan);
  }

  function redrawRow(plan, row) {
    const focused = document.activeElement?.closest?.(".plan-row") === row.element;
    drawPlan(plan);
    if (focused) (row.element.querySelector("input[type=checkbox]") || row.element.querySelector(".plan-edit"))?.focus();
  }

  function drawStatus(working = "") {
    for (const plan of plans) {
      const statusNode = plan.status;
      statusNode.replaceChildren();
      statusNode.classList.remove("tone-critical");
      const planHasEdits = Boolean(edits[plan.location]);
      const isTarget = plan === activePlan;

      if (!connection.editable) {
        statusNode.hidden = !planHasEdits;
        plan.footer.hidden = !planHasEdits;
        if (planHasEdits) {
          statusNode.textContent = record.saved_at
            ? `Saved ${controls.time(record.saved_at)}`
            : "Saved amendments";
        }
        continue;
      }

      plan.footer.hidden = false;
      if (isTarget && conflict) {
        statusNode.hidden = false;
        statusNode.append(make("span", "Changed in another tab. "));
        const loadButton = make("button", "Load latest", "quiet");
        const keepButton = make("button", "Keep mine", "quiet");
        loadButton.type = keepButton.type = "button";
        loadButton.onclick = loadSaved;
        keepButton.onclick = keepMine;
        statusNode.append(loadButton, keepButton);
        continue;
      }
      if (isTarget && failed) {
        // The edits stay on the page; Try again sends them once more.
        statusNode.hidden = false;
        statusNode.classList.add("tone-critical");
        const words = make("span", "Not saved ·");
        words.title = failed;
        const retryButton = make("button", "Try again", "quiet");
        retryButton.type = "button";
        retryButton.onclick = () => save(plan);
        statusNode.append(words, retryButton);
        continue;
      }
      if (isTarget && working) {
        statusNode.hidden = false;
        statusNode.textContent = working;
        continue;
      }
      if (removal?.plan === plan) {
        statusNode.hidden = false;
        statusNode.append(make("span", `Removed “${removal.change.target}” ·`));
        const undoButton = make("button", "Undo", "quiet plan-undo");
        undoButton.type = "button";
        undoButton.onclick = () => {
          const {change, position} = removal;
          const edit = planEdit(plan.location);
          edit.added.splice(Math.min(position, edit.added.length), 0, change);
          removal = null;
          drawPlan(plan);
          drawStatus();
          plan.list.querySelector(`[data-added="${change.id}"] .plan-edit`)?.focus();
          save(plan);
        };
        statusNode.append(undoButton);
        continue;
      }
      statusNode.hidden = !planHasEdits;
      statusNode.textContent = planHasEdits ? savedCaption : "";
    }
  }

  function drawAll() {
    for (const plan of plans) drawPlan(plan);
    drawStatus();
  }

  // ---- Inline Forms
  function autoSizeTextarea(textarea) {
    if (CSS.supports("field-sizing", "content")) return;
    const fit = () => {
      textarea.style.height = "auto";
      const border = textarea.offsetHeight - textarea.clientHeight;
      textarea.style.height = `${textarea.scrollHeight + border}px`;
    };
    textarea.addEventListener("input", fit);
    requestAnimationFrame(fit);
  }

  // Every field wraps its text, so a long target is read whole on a phone instead of scrolling inside one line. A
  // single-line field (a target) takes no line breaks: Enter submits, as it would in a text input.
  function createField(label, value, {multiline = false, required = false, placeholder = ""} = {}) {
    const wrapper = make("label", null, "plan-field");
    wrapper.append(make("span", label, "plan-field-label"));
    const input = make("textarea");
    input.value = value || "";
    input.placeholder = placeholder;
    input.required = required;
    input.maxLength = multiline ? 1000 : 200;
    input.rows = 1;
    autoSizeTextarea(input);
    if (!multiline) {
      input.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          input.form?.requestSubmit();
        }
      });
      input.addEventListener("input", () => {
        if (/[\r\n]/.test(input.value)) input.value = input.value.replace(/\s*[\r\n]+\s*/g, " ");
      });
    }
    wrapper.append(input);
    return {wrapper, input};
  }

  function createForm({heading, metaNodes = [], referencePairs = [], fields, buttons, onCancel}) {
    const element = make("form", null, "plan-form");
    element.noValidate = true;

    const head = make("div", null, "plan-form-head");
    head.append(make("p", heading, "plan-form-heading"));
    if (metaNodes.length) {
      const meta = make("div", null, "plan-subline");
      meta.append(...metaNodes);
      head.append(meta);
    }
    element.append(head);

    if (referencePairs.length) {
      const reference = make("dl", null, "plan-form-reference");
      if (referencePairs.length === 2 && referencePairs.every(([, value]) => value.length <= PAIRED_LIMIT)) {
        reference.classList.add("plan-form-reference--paired");
      }
      for (const [term, definition] of referencePairs) {
        const cell = make("div");
        cell.append(make("dt", term), make("dd", definition));
        reference.append(cell);
      }
      element.append(reference);
    }

    const fieldGroup = make("div", null, "plan-form-fields");
    fieldGroup.append(...fields.map(entry => entry.wrapper));
    element.append(fieldGroup);

    const strip = make("div", null, "plan-form-buttons");
    for (const {label, className, submit = false, handler = null} of buttons) {
      const button = make("button", label, className);
      button.type = submit ? "submit" : "button";
      if (!submit && handler) button.onclick = handler;
      strip.append(button);
    }
    element.append(strip);
    element.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCancel();
      }
    });
    return element;
  }

  function openRowForm(plan, row) {
    const edit = rowEdit(plan.location, row.index);
    const target = createField("Target", edit.target ?? row.target, {required: true});
    const fields = [target];
    const proposed = row.action === "remove" ? null : createField(
      row.action === "unchanged" ? "Proposed (optional)" : "Proposed",
      edit.proposed ?? row.proposed ?? "",
      {multiline: true},
    );
    if (proposed) fields.push(proposed);
    const note = createField("Note for the agent", edit.note, {multiline: true, placeholder: "Optional"});
    fields.push(note);

    const metaNodes = [make("span", KINDS[row.action] || row.action, "plan-action")];
    if (row.scope !== null) metaNodes.push(make("span", row.scope, "plan-context"));

    // The field already holds the agent's proposal until the user changes it; only then is it repeated for reference.
    const referencePairs = [];
    if (row.current !== null) referencePairs.push(["Now", row.current]);
    // The agent's proposal stays in view as a reference while the person rewrites the Proposed field below it.
    if (row.proposed !== null) referencePairs.push(["Agent's version", row.proposed]);

    const close = () => {
      drawPlan(plan);
      drawStatus();
      row.element.querySelector(".plan-edit")?.focus();
    };

    const buttons = [
      {label: "Done", className: "primary", submit: true},
      {label: "Cancel", className: "quiet", handler: close},
    ];
    if (Object.keys(edit).some(key => key !== "included")) {
      buttons.push({
        label: "Use agent's version",
        className: "quiet plan-restore",
        handler: () => {
          const next = planEdit(plan.location).rows[row.index] || {};
          delete next.target;
          delete next.proposed;
          delete next.note;
          removal = null;
          close();
          save(plan);
        },
      });
    }

    const formElement = createForm({
      heading: row.action === "unchanged" ? "Propose a change" : "Edit change",
      metaNodes,
      referencePairs,
      fields,
      buttons,
      onCancel: close,
    });

    target.input.addEventListener("input", () => target.input.setCustomValidity(""));
    formElement.onsubmit = event => {
      event.preventDefault();
      const value = target.input.value.replace(/\s+/g, " ").trim();
      if (!value) {
        target.input.setCustomValidity("Enter what changes.");
        target.input.reportValidity();
        return;
      }
      const next = planEdit(plan.location).rows[row.index] ||= {};
      if (value !== row.target) next.target = value;
      else delete next.target;
      if (proposed) {
        const text = proposed.input.value.trim();
        if (text !== (row.proposed || "")) next.proposed = text;
        else delete next.proposed;
      }
      const words = note.input.value.trim();
      if (words) next.note = words;
      else delete next.note;
      removal = null;
      close();
      save(plan);
    };

    row.element.dataset.editing = "true";
    row.element.replaceChildren(formElement);
    (proposed || target).input.focus();
  }

  function openAddedForm(plan, existingElement, change) {
    plan.list.querySelectorAll(":scope > .plan-row--form").forEach(node => node.remove());
    const target = createField("Target", change?.target, {required: true, placeholder: "What changes"});
    const proposed = createField("Proposed", change?.proposed, {multiline: true, required: true, placeholder: "New value or rule"});
    const note = createField("Note for the agent", change?.note, {multiline: true, placeholder: "Optional"});
    const holder = existingElement || make("li", null, "plan-row plan-row--form");

    const close = () => {
      drawPlan(plan);
      drawStatus();
      (change
        ? plan.list.querySelector(`[data-added="${change.id}"] .plan-edit`)
        : plan.footer.querySelector(".plan-add"))?.focus();
    };

    const formElement = createForm({
      heading: change ? "Edit your change" : "Add a change",
      fields: [target, proposed, note],
      buttons: [
        {label: change ? "Done" : "Add", className: "primary", submit: true},
        {label: "Cancel", className: "quiet", handler: close},
      ],
      onCancel: close,
    });

    // Nothing is saved until Add, and Add waits until the change has a target and a proposed state.
    const commitButton = formElement.querySelector("button[type=submit]");
    const complete = () => Boolean(target.input.value.trim() && proposed.input.value.trim());
    const sync = () => { commitButton.disabled = !complete(); };
    target.input.addEventListener("input", sync);
    proposed.input.addEventListener("input", sync);
    sync();

    formElement.onsubmit = event => {
      event.preventDefault();
      if (!complete()) return;
      const entry = {id: change?.id || newIdentifier(), target: target.input.value.trim(), proposed: proposed.input.value.trim()};
      if (note.input.value.trim()) entry.note = note.input.value.trim();
      const edit = planEdit(plan.location);
      edit.added = change
        ? edit.added.map(existing => existing.id === change.id ? entry : existing)
        : [...edit.added, entry];
      removal = null;
      drawPlan(plan);
      drawStatus();
      plan.list.querySelector(`[data-added="${entry.id}"] .plan-edit`)?.focus();
      save(plan);
    };

    if (existingElement) {
      existingElement.dataset.editing = "true";
      existingElement.replaceChildren(formElement);
    } else {
      holder.append(formElement);
      const anchor = unchangedInsertionAnchor(plan);
      if (anchor) plan.list.insertBefore(holder, anchor);
      else plan.list.append(holder);
      const addButton = plan.footer.querySelector(":scope > .plan-add");
      if (addButton) addButton.hidden = true;
    }
    target.input.focus();
  }

  window.StatusPlanEdits = {summary: () => connection.summary || []};
  drawAll();
})();
