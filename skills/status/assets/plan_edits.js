"use strict";
// The user's edits to a version's change plans: skip a row, change its target or proposed state, leave a note,
// add a change of his own. Edits are saved on the service as he makes them and travel to the agent with his
// next Approve, Done or Reply. A page for an earlier version shows the edits saved on it without controls.
(() => {
  const configuration = JSON.parse(document.getElementById("status-configuration")?.textContent || "{}");
  const connection = configuration.plan_edits;
  const controls = window.StatusControls;
  if (!connection || !controls) return;
  const {make, request} = controls;
  const SYMBOLS = {add: "+", modify: "~", replace: "−/+", remove: "−", unchanged: "="};
  const ACTIONS = {add: "Add", modify: "Modify", replace: "Replace", remove: "Remove", unchanged: "Unchanged"};

  let record = connection.record || {revision: 0, plans: {}};
  let edits = structuredClone(record.plans || {});
  let saving = null, queued = false, conflict = false, failed = "";

  // The agent's rows, read once from the page as the service rendered them.
  const plans = [...document.querySelectorAll(".plan-diff[data-plan]")].map(element => ({
    element, location: element.dataset.plan,
    rows: [...element.querySelectorAll(":scope > .plan-rows > li[data-row]")].map(row => ({
      element: row, index: row.dataset.row, action: row.dataset.action,
      target: row.querySelector(".plan-target strong")?.textContent || "",
      current: stateText(row, "Current"), proposed: stateText(row, "Proposed"),
      original: row.cloneNode(true),
    })),
  }));
  if (!plans.length) return;

  function stateText(row, label) {
    const term = [...row.querySelectorAll(".plan-states dt")].find(dt => dt.textContent === label);
    return term ? term.nextElementSibling.textContent : null;
  }
  const planEdit = location => (edits[location] ||= {rows: {}, added: []});
  const rowEdit = (location, index) => edits[location]?.rows?.[index] || {};
  const newIdentifier = () => Math.random().toString(36).slice(2, 10);

  function prune() {
    for (const [location, edit] of Object.entries(edits)) {
      for (const [index, row] of Object.entries(edit.rows || {})) if (!Object.keys(row).length) delete edit.rows[index];
      if (!Object.keys(edit.rows || {}).length && !(edit.added || []).length) delete edits[location];
    }
  }

  // ---- Saving: one request at a time; a change made while one is in flight is saved after it.
  async function save() {
    prune();
    if (saving) { queued = true; return; }
    failed = ""; drawStatus("Saving…");
    saving = request("/api/plan-edits", {kind: connection.kind, id: connection.id, revision: record.revision, plans: edits});
    try {
      const result = await saving;
      record = result.record;
      connection.summary = result.summary;
      conflict = false;
    } catch (error) {
      if (error.status === 409) conflict = true;
      else failed = error.message || "Your plan changes could not be saved.";
    } finally {
      saving = null;
    }
    if (queued && !conflict && !failed) { queued = false; return save(); }
    queued = false;
    drawStatus();
  }

  async function loadSaved() {
    try {
      const result = await request(`/api/plan-edits/${connection.kind}/${connection.id}`);
      record = result.record || {revision: 0, plans: {}};
      edits = structuredClone(record.plans || {});
      connection.summary = result.summary;
      conflict = false; failed = "";
      drawAll();
    } catch (error) {
      failed = error.message; drawStatus();
    }
  }

  async function keepMine() {
    try {
      const result = await request(`/api/plan-edits/${connection.kind}/${connection.id}`);
      record = {...record, revision: (result.record || {}).revision || 0};
      conflict = false;
      save();
    } catch (error) {
      failed = error.message; drawStatus();
    }
  }

  // ---- Drawing
  function changeCount(plan) {
    const edit = edits[plan.location] || {};
    const rows = Object.values(edit.rows || {});
    const skipped = rows.filter(row => row.included === false).length;
    const changed = rows.filter(row => "target" in row || "proposed" in row).length;
    const noted = rows.filter(row => row.note).length;
    const added = (edit.added || []).length;
    return [skipped && `${skipped} skipped`, changed && `${changed} changed`, noted && `${plural(noted, "note")}`,
            added && `${added} added`].filter(Boolean);
  }
  const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

  function drawCounts(plan) {
    const list = plan.element.querySelector(":scope > .plan-counts");
    list?.querySelector(".plan-count-yours")?.remove();
    const parts = changeCount(plan);
    if (list && parts.length) list.append(make("li", "Your changes: " + parts.join(" · "), "plan-count-yours"));
  }

  function drawRow(plan, row) {
    const edit = rowEdit(plan.location, row.index);
    const included = edit.included !== false;
    const element = row.original.cloneNode(true);
    element.classList.add("plan-row");
    element.dataset.included = String(included);
    const body = make("div", null, "plan-body");
    body.append(...element.childNodes);
    if ("target" in edit) body.querySelector(".plan-target strong").textContent = edit.target;
    if ("proposed" in edit) {
      const term = [...body.querySelectorAll(".plan-states dt")].find(dt => dt.textContent === "Proposed");
      if (term) { term.textContent = "Your proposal"; term.nextElementSibling.textContent = edit.proposed || "—"; }
    }
    const marks = [!included && "Skipped", ("target" in edit || "proposed" in edit) && "Changed by you"].filter(Boolean);
    const head = body.querySelector(".plan-target");
    if (marks.length) head.append(make("span", marks.join(" · "), "plan-mark"));
    if (edit.note) body.append(noteLine(edit.note));
    if (connection.editable) {
      const toggle = make("label", null, "plan-include");
      const box = make("input");
      box.type = "checkbox"; box.checked = included;
      box.setAttribute("aria-label", `Include ${edit.target || row.target}`);
      box.onchange = () => {
        const next = planEdit(plan.location).rows[row.index] ||= {};
        if (box.checked) delete next.included; else next.included = false;
        redraw(plan, row); save();
      };
      toggle.append(box);
      const editButton = make("button", "Edit", "quiet plan-edit");
      editButton.type = "button";
      editButton.setAttribute("aria-label", `Edit ${edit.target || row.target}`);
      editButton.onclick = () => openRowForm(plan, row);
      head.append(editButton);
      element.replaceChildren(toggle, body);
    } else {
      element.replaceChildren(body);
    }
    row.element.replaceWith(element);
    row.element = element;
  }

  function noteLine(text) {
    const note = make("p", null, "plan-note");
    note.append(make("span", "Your note"), document.createTextNode(" " + text));
    return note;
  }

  function addedRow(plan, change) {
    const element = make("li", null, "plan-row plan-row--yours");
    element.dataset.included = "true";
    const body = make("div", null, "plan-body");
    const head = make("div", null, "plan-target");
    const action = make("span", null, "plan-action");
    action.append(make("span", SYMBOLS.add), document.createTextNode(" " + ACTIONS.add));
    action.firstChild.setAttribute("aria-hidden", "true");
    head.append(make("strong", change.target), action, make("span", "Added by you", "plan-mark"));
    body.append(head);
    if (change.proposed) {
      const states = make("dl", null, "plan-states"), pair = make("div");
      pair.append(make("dt", "Proposed"), make("dd", change.proposed));
      states.append(pair); body.append(states);
    }
    if (change.note) body.append(noteLine(change.note));
    if (connection.editable) {
      const editButton = make("button", "Edit", "quiet plan-edit");
      editButton.type = "button";
      editButton.setAttribute("aria-label", `Edit ${change.target}`);
      editButton.onclick = () => openAddedForm(plan, element, change);
      head.append(editButton);
      const spacer = make("span", null, "plan-include");
      spacer.setAttribute("aria-hidden", "true");
      element.append(spacer);
    }
    element.append(body);
    return element;
  }

  function drawPlan(plan) {
    for (const row of plan.rows) drawRow(plan, row);
    const list = plan.element.querySelector(":scope > .plan-rows");
    list.querySelectorAll(":scope > .plan-row--yours, :scope > .plan-row--form").forEach(element => element.remove());
    for (const change of edits[plan.location]?.added || []) list.append(addedRow(plan, change));
    plan.element.querySelector(":scope > .plan-add")?.remove();
    if (connection.editable) {
      const add = make("button", "Add a change", "quiet plan-add");
      add.type = "button";
      add.prepend(make("span", "+ "));
      add.firstChild.setAttribute("aria-hidden", "true");
      add.onclick = () => openAddedForm(plan, null, null);
      list.after(add);
    }
    drawCounts(plan);
  }

  function redraw(plan, row) {
    const focused = document.activeElement?.closest?.(".plan-row") === row.element;
    drawRow(plan, row); drawCounts(plan);
    if (focused) row.element.querySelector("input[type=checkbox]")?.focus();
  }

  function drawAll() { for (const plan of plans) drawPlan(plan); drawStatus(); }

  const statusLine = make("p", null, "plan-save-status");
  statusLine.setAttribute("role", "status");
  plans.at(-1).element.append(statusLine);

  function drawStatus(working) {
    statusLine.replaceChildren();
    const anything = Object.keys(edits).length > 0;
    if (!connection.editable) {
      statusLine.hidden = !anything;
      if (anything) statusLine.textContent = record.saved_at
        ? `Your changes to this version's plan, saved ${controls.time(record.saved_at)}.`
        : "Your changes to this version's plan.";
      return;
    }
    if (conflict) {
      statusLine.hidden = false;
      statusLine.append(make("span", "This plan was changed in another page. "));
      const load = make("button", "Show those changes", "quiet"), keep = make("button", "Keep mine", "quiet");
      load.type = keep.type = "button"; load.onclick = loadSaved; keep.onclick = keepMine;
      statusLine.append(load, keep);
      return;
    }
    if (failed) {
      statusLine.hidden = false;
      statusLine.append(make("span", failed + " Your changes are still here. ", "tone-critical"));
      const retry = make("button", "Try again", "quiet");
      retry.type = "button"; retry.onclick = save;
      statusLine.append(retry);
      return;
    }
    statusLine.hidden = !anything && !working;
    statusLine.textContent = working || (anything ? "Saved. The agent gets your plan changes with your next Approve, Done or Reply." : "");
  }

  // ---- Forms
  function field(label, value, {multiline = false, required = false, placeholder = ""} = {}) {
    const wrapper = make("label", null, "plan-field");
    wrapper.append(make("span", label));
    const input = make(multiline ? "textarea" : "input");
    if (!multiline) input.type = "text";
    input.value = value || "";
    input.placeholder = placeholder;
    input.required = required;
    input.maxLength = multiline ? 1000 : 200;
    if (multiline) input.rows = 2;
    wrapper.append(input);
    return {wrapper, input};
  }

  function form(fields, buttons, onCancel) {
    const element = make("form", null, "plan-form");
    element.noValidate = true;
    element.append(...fields.map(entry => entry.wrapper));
    const strip = make("div", null, "plan-form-buttons");
    for (const [label, className, handler] of buttons) {
      const button = make("button", label, className);
      button.type = className.includes("secondary") ? "submit" : "button";
      if (button.type === "button") button.onclick = handler;
      strip.append(button);
    }
    element.append(strip);
    element.addEventListener("keydown", event => { if (event.key === "Escape") { event.preventDefault(); onCancel(); } });
    return element;
  }

  function openRowForm(plan, row) {
    const edit = rowEdit(plan.location, row.index);
    const target = field("Target", edit.target ?? row.target, {required: true});
    const entries = [target];
    const proposed = row.action === "remove" ? null
      : field(row.action === "unchanged" ? "Proposed (optional)" : "Proposed", edit.proposed ?? row.proposed ?? "", {multiline: true});
    if (proposed) entries.push(proposed);
    const note = field("Note for the agent", edit.note, {multiline: true, placeholder: "Optional"});
    entries.push(note);
    const close = () => { drawRow(plan, row); row.element.querySelector(".plan-edit")?.focus(); };
    const buttons = [["Done", "secondary", null], ["Cancel", "quiet", close]];
    if (Object.keys(edit).some(key => key !== "included")) buttons.push(["Use the agent's version", "quiet plan-restore", () => {
      const next = planEdit(plan.location).rows[row.index] || {};
      delete next.target; delete next.proposed; delete next.note;
      close(); drawCounts(plan); save();
    }]);
    const element = form(entries, buttons, close);
    element.onsubmit = event => {
      event.preventDefault();
      const value = target.input.value.trim();
      if (!value) { target.input.setCustomValidity("Name what changes."); target.input.reportValidity(); return; }
      const next = planEdit(plan.location).rows[row.index] ||= {};
      if (value !== row.target) next.target = value; else delete next.target;
      if (proposed) {
        const text = proposed.input.value.trim();
        if (text !== (row.proposed || "")) next.proposed = text; else delete next.proposed;
      }
      const words = note.input.value.trim();
      if (words) next.note = words; else delete next.note;
      close(); drawCounts(plan); save();
    };
    const body = row.element.querySelector(".plan-body");
    body.replaceChildren(element);
    target.input.focus();
  }

  function openAddedForm(plan, element, change) {
    const target = field("Target", change?.target, {required: true, placeholder: "What changes"});
    const proposed = field("Proposed", change?.proposed, {multiline: true, placeholder: "What it becomes"});
    const note = field("Note for the agent", change?.note, {multiline: true, placeholder: "Optional"});
    const holder = element || make("li", null, "plan-row plan-row--form");
    const list = plan.element.querySelector(":scope > .plan-rows");
    const close = () => { drawPlan(plan); (element ? null : plan.element.querySelector(".plan-add"))?.focus(); };
    const buttons = [[change ? "Done" : "Add", "secondary", null], ["Cancel", "quiet", close]];
    if (change) buttons.push(["Delete this change", "quiet plan-delete", () => {
      const edit = planEdit(plan.location);
      edit.added = edit.added.filter(entry => entry.id !== change.id);
      close(); save();
    }]);
    const formElement = form([target, proposed, note], buttons, close);
    formElement.onsubmit = event => {
      event.preventDefault();
      const value = target.input.value.trim();
      if (!value) { target.input.setCustomValidity("Name what changes."); target.input.reportValidity(); return; }
      const entry = {id: change?.id || newIdentifier(), target: value};
      if (proposed.input.value.trim()) entry.proposed = proposed.input.value.trim();
      if (note.input.value.trim()) entry.note = note.input.value.trim();
      const edit = planEdit(plan.location);
      edit.added = change ? edit.added.map(existing => existing.id === change.id ? entry : existing) : [...edit.added, entry];
      drawPlan(plan);
      const rows = plan.element.querySelectorAll(":scope > .plan-rows > .plan-row--yours");
      [...rows].find(row => row.querySelector("strong")?.textContent === entry.target)?.querySelector(".plan-edit")?.focus();
      save();
    };
    target.input.addEventListener("input", () => target.input.setCustomValidity(""));
    if (element) { element.replaceChildren(formElement); }
    else { holder.append(formElement); list.append(holder); plan.element.querySelector(":scope > .plan-add")?.remove(); }
    target.input.focus();
  }

  window.StatusPlanEdits = {summary: () => connection.summary || []};
  drawAll();
})();
