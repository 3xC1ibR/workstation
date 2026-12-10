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
  const ACTIONS = {add: "Add", modify: "Modify", replace: "Replace", remove: "Remove", unchanged: "Unchanged"};

  let record = connection.record || {revision: 0, plans: {}};
  let edits = structuredClone(record.plans || {});
  let saving = null, queued = false, conflict = false, failed = "";

  function stateText(row, label) {
    const term = [...row.querySelectorAll(".plan-states dt")].find(dt => dt.textContent === label);
    return term ? term.nextElementSibling.textContent : null;
  }

  function effectText(row) {
    const textNode = row.querySelector(".plan-effect-text");
    if (textNode) return textNode.textContent;
    const paragraph = row.querySelector(".plan-effect");
    if (!paragraph) return null;
    const clone = paragraph.cloneNode(true);
    clone.querySelector("span")?.remove();
    return clone.textContent.trim() || null;
  }

  // Read the server-rendered plans once and upgrade each into a framed review ledger.
  const plans = [...document.querySelectorAll(".plan-diff[data-plan]")].map(element => {
    const list = element.querySelector(":scope > .plan-rows");
    const rows = [...(list?.querySelectorAll(":scope > li[data-row]") || [])].map(row => ({
      element: row,
      index: row.dataset.row,
      action: row.dataset.action,
      target: row.querySelector(".plan-target strong")?.textContent || "",
      context: row.querySelector(".plan-context")?.textContent || "",
      current: stateText(row, "Current"),
      proposed: stateText(row, "Proposed"),
      effect: effectText(row),
    }));
    element.dataset.enhanced = "true";
    element.querySelector(":scope > .plan-counts")?.remove();
    const ledger = make("div", null, "plan-ledger");
    const bar = make("div", null, "plan-bar");
    const footer = make("div", null, "plan-footer");
    const status = make("p", null, "plan-save-status");
    status.setAttribute("role", "status");
    list.before(ledger);
    ledger.append(bar, list, footer);
    footer.append(status);
    return {element, location: element.dataset.plan, ledger, bar, list, footer, status, rows};
  });
  if (!plans.length) return;

  let activePlan = plans.at(-1);

  // Provide a quiet footer Feedback link on narrow viewports where the floating widget is suppressed over plans.
  const mainElement = document.querySelector("main");
  if (mainElement && !mainElement.querySelector(".plan-feedback-foot")) {
    const foot = make("p", null, "plan-feedback-foot");
    const link = make("a", "Feedback", "quiet-link");
    const host = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname)
      ? "rs-macbook-pro.tailffa31c.ts.net" : location.hostname;
    link.href = `https://${host}:8447/feedback?application=status`;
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

  // Compute plain-language counts for the ledger header bar without algebraic symbols or duplicated summary lines.
  function drawBar(plan) {
    const edit = edits[plan.location] || {};
    const rowEdits = edit.rows || {};
    const addedCount = (edit.added || []).length;

    let activeIncluded = addedCount;
    let proposedTotal = 0;
    let unchangedCount = 0;
    let skippedCount = 0;
    let amendedCount = 0;
    let standaloneNotes = 0;

    for (const row of plan.rows) {
      const currentEdit = rowEdits[row.index] || {};
      const included = currentEdit.included !== false;
      const amended = "target" in currentEdit || "proposed" in currentEdit;
      if (row.action === "unchanged" && !amended) {
        unchangedCount += 1;
        if (!included) skippedCount += 1;
      } else {
        proposedTotal += 1;
        if (included) activeIncluded += 1;
        else skippedCount += 1;
      }
      if (amended) amendedCount += 1;
      else if (currentEdit.note && included) standaloneNotes += 1;
    }

    const modifications = [
      amendedCount && `${amendedCount} edited`,
      skippedCount && `${skippedCount} skipped`,
      addedCount && `${addedCount} added`,
      standaloneNotes && plural(standaloneNotes, "note"),
    ].filter(Boolean);

    plan.bar.replaceChildren();
    if (modifications.length) {
      const lead = make("span", plural(activeIncluded, "change") + " included", "plan-tally-primary");
      const detail = make("span", modifications.join(" · "), "plan-tally-detail");
      plan.bar.append(lead, detail);
    } else {
      const parts = [];
      if (proposedTotal > 0) parts.push(plural(proposedTotal, "proposed change"));
      else parts.push("No proposed changes");
      if (unchangedCount > 0) parts.push(`${unchangedCount} unchanged`);
      plan.bar.append(make("span", parts.join(" · "), "plan-tally-quiet"));
    }
  }

  function buildNoteLine(text) {
    const note = make("p", null, "plan-note");
    note.append(make("span", "Your note", "plan-note-label"), make("span", text, "plan-note-text"));
    return note;
  }

  function buildEffectLine(text, amended) {
    const effect = make("p", null, "plan-effect");
    effect.append(
      make("span", amended ? "Agent's effect" : "Effect", "plan-effect-label"),
      make("span", text, "plan-effect-text"),
    );
    return effect;
  }

  function drawRow(plan, row) {
    const edit = rowEdit(plan.location, row.index);
    const included = edit.included !== false;
    const hasTargetEdit = "target" in edit;
    const hasProposedEdit = "proposed" in edit;
    const amended = hasTargetEdit || hasProposedEdit;
    const quietUnchanged = row.action === "unchanged" && !amended;

    const element = make("li", null, "plan-row");
    element.dataset.row = row.index;
    element.dataset.action = row.action;
    element.dataset.included = String(included);
    element.dataset.edited = String(amended);

    const header = make("div", null, "plan-target");
    const titleGroup = make("div", null, "plan-title-group");
    const titleLine = make("div", null, "plan-title-line");
    const currentTarget = edit.target ?? row.target;
    titleLine.append(make("strong", currentTarget));
    if (hasTargetEdit) titleLine.append(make("span", `Was ${row.target}`, "plan-was"));

    const subline = make("div", null, "plan-subline");
    subline.append(make("span", ACTIONS[row.action] || row.action, "plan-action"));
    if (row.context) subline.append(make("span", row.context, "plan-context"));
    if (amended) subline.append(make("span", "Edited", "plan-mark plan-mark--edited"));
    if (!included && !connection.editable) subline.append(make("span", "Skipped", "plan-mark plan-mark--skipped"));
    titleGroup.append(titleLine, subline);
    header.append(titleGroup);

    if (connection.editable) {
      const controlStrip = make("div", null, "plan-controls");
      const toggle = make("label", null, "plan-include");
      const checkbox = make("input");
      checkbox.type = "checkbox";
      checkbox.checked = included;
      const actionVerb = quietUnchanged ? "Keep" : "Include";
      checkbox.setAttribute("aria-label", `${actionVerb} ${currentTarget}`);
      checkbox.onchange = () => {
        const next = planEdit(plan.location).rows[row.index] ||= {};
        if (checkbox.checked) delete next.included;
        else next.included = false;
        redrawRow(plan, row);
        save(plan);
      };
      const toggleText = !included ? "Skipped" : quietUnchanged ? "Keep" : "Include";
      toggle.append(checkbox, make("span", toggleText, "plan-include-label"));

      const editButton = make("button", "Edit", "quiet plan-edit");
      editButton.type = "button";
      editButton.setAttribute("aria-label", `Edit ${currentTarget}`);
      editButton.onclick = () => openRowForm(plan, row);

      controlStrip.append(toggle, editButton);
      header.append(controlStrip);
    }

    element.append(header);

    // Skipped items collapse secondary diff details so active proposals hold visual priority; user notes remain visible.
    if (included) {
      const showCurrent = row.current !== null;
      const showProposed = hasProposedEdit || row.proposed !== null;
      if (showCurrent || showProposed) {
        const states = make("dl", null, "plan-states");
        if (showCurrent) {
          const pair = make("div", null, "plan-state-current");
          pair.append(make("dt", "Current"), make("dd", row.current));
          states.append(pair);
        }
        if (showProposed) {
          const pair = make("div", null, "plan-state-proposed");
          pair.append(make("dt", hasProposedEdit ? "Your proposal" : "Proposed"));
          const valueNode = make("dd");
          const activeValue = (hasProposedEdit ? edit.proposed : row.proposed) || "—";
          valueNode.append(make("span", activeValue, "plan-state-value"));
          if (hasProposedEdit && row.proposed) {
            const original = make("span", "Agent proposed ", "plan-original");
            original.append(make("s", row.proposed));
            valueNode.append(original);
          }
          pair.append(valueNode);
          states.append(pair);
        }
        element.append(states);
      }
      if (edit.note) element.append(buildNoteLine(edit.note));
      if (row.effect) element.append(buildEffectLine(row.effect, amended));
    } else if (edit.note) {
      element.append(buildNoteLine(edit.note));
    }

    row.element.replaceWith(element);
    row.element = element;
  }

  function buildAddedRow(plan, change) {
    const element = make("li", null, "plan-row plan-row--yours");
    element.dataset.included = "true";
    element.dataset.edited = "true";

    const header = make("div", null, "plan-target");
    const titleGroup = make("div", null, "plan-title-group");
    const titleLine = make("div", null, "plan-title-line");
    titleLine.append(make("strong", change.target));
    const subline = make("div", null, "plan-subline");
    subline.append(make("span", ACTIONS.add, "plan-action"), make("span", "Added by you", "plan-mark plan-mark--yours"));
    titleGroup.append(titleLine, subline);
    header.append(titleGroup);

    if (connection.editable) {
      const controlStrip = make("div", null, "plan-controls");
      const editButton = make("button", "Edit", "quiet plan-edit");
      editButton.type = "button";
      editButton.setAttribute("aria-label", `Edit ${change.target}`);
      editButton.onclick = () => openAddedForm(plan, element, change);
      controlStrip.append(editButton);
      header.append(controlStrip);
    }

    element.append(header);

    if (change.proposed) {
      const states = make("dl", null, "plan-states");
      const pair = make("div", null, "plan-state-proposed");
      pair.append(make("dt", "Proposed"), make("dd", change.proposed));
      states.append(pair);
      element.append(states);
    }
    if (change.note) element.append(buildNoteLine(change.note));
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
    if (focused) row.element.querySelector("input[type=checkbox]")?.focus();
  }

  function drawStatus(working = "") {
    for (const plan of plans) {
      const statusNode = plan.status;
      statusNode.replaceChildren();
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
        statusNode.hidden = false;
        statusNode.append(make("span", `${failed} `, "tone-critical"));
        const retryButton = make("button", "Try again", "quiet");
        retryButton.type = "button";
        retryButton.onclick = () => save(plan);
        statusNode.append(retryButton);
        continue;
      }
      if (isTarget && working) {
        statusNode.hidden = false;
        statusNode.textContent = working;
        continue;
      }
      statusNode.hidden = !planHasEdits;
      statusNode.textContent = planHasEdits ? "Saved · Sent when you respond" : "";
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

  function createField(label, value, {multiline = false, required = false, placeholder = ""} = {}) {
    const wrapper = make("label", null, "plan-field");
    wrapper.append(make("span", label, "plan-field-label"));
    const input = make(multiline ? "textarea" : "input");
    if (!multiline) input.type = "text";
    input.value = value || "";
    input.placeholder = placeholder;
    input.required = required;
    input.maxLength = multiline ? 1000 : 200;
    if (multiline) {
      input.rows = 1;
      autoSizeTextarea(input);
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

    const metaNodes = [make("span", ACTIONS[row.action] || row.action, "plan-action")];
    if (row.context) metaNodes.push(make("span", row.context, "plan-context"));

    const referencePairs = [];
    if (row.current !== null) referencePairs.push(["Current", row.current]);
    if (row.proposed !== null) referencePairs.push(["Agent proposed", row.proposed]);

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
          close();
          save(plan);
        },
      });
    }

    const formElement = createForm({
      heading: row.action === "unchanged" ? "Propose a change" : "Edit proposal",
      metaNodes,
      referencePairs,
      fields,
      buttons,
      onCancel: close,
    });

    target.input.addEventListener("input", () => target.input.setCustomValidity(""));
    formElement.onsubmit = event => {
      event.preventDefault();
      const value = target.input.value.trim();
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
      close();
      save(plan);
    };

    row.element.dataset.editing = "true";
    row.element.replaceChildren(formElement);
    target.input.focus();
  }

  function openAddedForm(plan, existingElement, change) {
    plan.list.querySelectorAll(":scope > .plan-row--form").forEach(node => node.remove());
    const target = createField("Target", change?.target, {required: true, placeholder: "What changes"});
    const proposed = createField("Proposed", change?.proposed, {multiline: true, placeholder: "New value or rule"});
    const note = createField("Note for the agent", change?.note, {multiline: true, placeholder: "Optional"});
    const holder = existingElement || make("li", null, "plan-row plan-row--form");

    const close = () => {
      drawPlan(plan);
      drawStatus();
      (existingElement ? null : plan.footer.querySelector(".plan-add"))?.focus();
    };

    const buttons = [
      {label: change ? "Done" : "Add", className: "primary", submit: true},
      {label: "Cancel", className: "quiet", handler: close},
    ];
    if (change) {
      buttons.push({
        label: "Remove",
        className: "quiet plan-delete",
        handler: () => {
          const edit = planEdit(plan.location);
          edit.added = edit.added.filter(entry => entry.id !== change.id);
          close();
          save(plan);
        },
      });
    }

    const formElement = createForm({
      heading: change ? "Edit your change" : "Add a change",
      fields: [target, proposed, note],
      buttons,
      onCancel: close,
    });

    target.input.addEventListener("input", () => target.input.setCustomValidity(""));
    formElement.onsubmit = event => {
      event.preventDefault();
      const value = target.input.value.trim();
      if (!value) {
        target.input.setCustomValidity("Enter what changes.");
        target.input.reportValidity();
        return;
      }
      const entry = {id: change?.id || newIdentifier(), target: value};
      if (proposed.input.value.trim()) entry.proposed = proposed.input.value.trim();
      if (note.input.value.trim()) entry.note = note.input.value.trim();
      const edit = planEdit(plan.location);
      edit.added = change
        ? edit.added.map(existing => existing.id === change.id ? entry : existing)
        : [...edit.added, entry];
      drawPlan(plan);
      drawStatus();
      const rows = plan.list.querySelectorAll(":scope > .plan-row--yours");
      [...rows].find(row => row.querySelector("strong")?.textContent === entry.target)?.querySelector(".plan-edit")?.focus();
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
