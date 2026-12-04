"use strict";
(() => {
  const base = document.documentElement.dataset.base;
  const byId = (id) => document.getElementById(id);
  const message = byId("message");
  let store, token, scopes, editing, busy = false;

  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function button(label, click, className) {
    const node = element("button", label, className);
    node.type = "button";
    node.addEventListener("click", click);
    return node;
  }
  async function request(route, options) {
    const response = await fetch(base + route, options);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "Status could not complete this request.");
    return body;
  }
  function announce(text, failed = false) {
    message.textContent = text;
    message.className = failed ? "failure" : "";
    message.setAttribute("role", failed ? "alert" : "status");
    if (failed) message.scrollIntoView({block: "nearest"});
  }
  async function save(action, id, fields) {
    if (busy) return;
    if (editing && !fields) {
      announce("Save or cancel the open instruction first.");
      editing.querySelector("textarea[name=preference]").focus();
      return;
    }
    busy = true;
    const body = {action, revision: store.revision, id, fields};
    byId("sections").inert = true;
    try {
      store = await request("/api/preferences", {method: "POST",
        headers: {"Content-Type": "application/json", "X-Status-Token": token}, body: JSON.stringify(body)});
      editing = null;
      render();
      const notice = {accept: "Preference accepted.", edit: "Preference updated.", add: "Preference added.",
                      dismiss: "Proposal dismissed.", delete: "Preference deleted."};
      announce(notice[action]);
      byId("sections").inert = false;
      byId("add").focus({preventScroll: true});
    } catch (error) {
      announce(error.message, true);
    } finally {
      busy = false;
      byId("sections").inert = false;
    }
  }
  function openEditor(host, record, trigger) {
    if (editing) {
      editing.querySelector("textarea[name=preference]").focus();
      announce("Save or cancel the open instruction first.");
      return;
    }
    const form = byId("editor").content.firstElementChild.cloneNode(true);
    editing = form;
    const controls = form.elements;
    const kind = controls.namedItem("kind");
    const domain = controls.namedItem("domain");
    const project = controls.namedItem("project");
    for (const [key, label] of Object.entries(scopes.domains)) domain.add(new Option(label, key));
    kind.value = record?.scope.kind || "global";
    if (kind.value === "domain") domain.value = record.scope.key;
    if (kind.value === "project") project.value = record.scope.key;
    controls.condition.value = record?.condition || "";
    controls.preference.value = record?.preference || "";
    function scopeChanged() {
      domain.parentElement.hidden = domain.disabled = kind.value !== "domain";
      project.parentElement.hidden = project.disabled = kind.value !== "project";
      project.required = !project.disabled;
    }
    scopeChanged();
    kind.onchange = scopeChanged;
    form.querySelector("[type=submit]").textContent = record?.status === "proposed" ? "Save & accept" : "Save";
    form.onsubmit = (event) => {
      event.preventDefault();
      const key = kind.value === "project" ? project.value.trim() : kind.value === "domain" ? domain.value : "";
      const action = !record ? "add" : record.status === "proposed" ? "accept" : "edit";
      save(action, record?.id, {scope: {kind: kind.value, key}, condition: controls.condition.value,
                               preference: controls.preference.value});
    };
    form.querySelector("[data-cancel]").onclick = () => {
      editing = null;
      form.remove();
      trigger.hidden = false;
      (trigger.matches("button") ? trigger : trigger.querySelector("button")).focus();
    };
    trigger.hidden = true;
    host.append(form);
    controls.preference.focus();
  }
  function evidence(record) {
    const details = element("details");
    details.append(element("summary", "Evidence & counterevidence"));
    const refs = element("div", undefined, "references");
    for (const [title, role] of [["Supporting evidence", "support"], ["Counterevidence", "counterevidence"]]) {
      const links = record.evidence_refs.filter(ref => (ref.role || "support") === role);
      if (!links.length && role === "support") continue;
      refs.append(element("strong", title));
      if (role === "counterevidence") {
        for (const note of record.counterevidence) refs.append(element("p", note));
        if (!record.counterevidence.length && !links.length) refs.append(element("p", "None recorded."));
      }
      if (links.length) {
        const list = element("ul");
        for (const ref of links) {
          const link = element("a", ref.label);
          link.href = ref.url.startsWith("/") ? base + ref.url : ref.url;
          const item = element("li");
          item.append(link);
          list.append(item);
        }
        refs.append(list);
      }
    }
    details.append(refs);
    return details;
  }
  function row(record) {
    const article = element("article", undefined, "preference-record");
    const scope = record.scope;
    const label = scope.kind === "global" ? "Global" : scope.kind === "domain"
      ? "Domain · " + scopes.domains[scope.key] : "Project · " + scope.key;
    article.append(element("p", label, "scope"), element("h3", record.preference));
    if (record.condition) article.append(element("p", record.condition, "condition"));
    if (record.evidence_refs.length) article.append(evidence(record));
    const actions = element("div", undefined, "preference-actions");
    const proposed = record.status === "proposed";
    if (proposed) actions.append(button("Accept", () => save("accept", record.id), "primary"));
    actions.append(button(proposed ? "Edit & accept" : "Edit", () => openEditor(article, record, actions)));
    actions.append(proposed ? button("Dismiss", () => save("dismiss", record.id), "quiet") :
      button("Delete", () => {
        if (window.confirm("Delete this active preference?")) save("delete", record.id);
      }, "quiet"));
    article.append(actions);
    return article;
  }
  function render() {
    byId("new-preference").replaceChildren();
    byId("add").hidden = false;
    for (const status of ["active", "proposed"]) {
      const records = store.preferences.filter(record => record.status === status);
      if (status === "proposed") {
        byId("jump").hidden = !records.length;
        byId("jump").textContent = "Review " + records.length + (records.length === 1 ? " proposal" : " proposals");
      }
      const host = byId(status);
      host.replaceChildren(...records.map(row));
      if (!records.length) host.append(element("p", status === "active" ? "No active preferences yet." : "No proposals to review.", "empty"));
    }
  }
  async function load() {
    try {
      const [config, preferences, catalog] = await Promise.all([
        request("/api/config"), request("/api/preferences"), request("/api/preference-scopes")]);
      token = config.token;
      store = preferences;
      scopes = catalog;
      for (const project of scopes.projects) byId("projects").append(new Option(project, project));
      render();
      byId("sections").hidden = false;
      announce("");
    } catch (error) {
      announce(error.message, true);
      message.append(" ", button("Retry", load));
    }
  }
  byId("add").onclick = () => openEditor(byId("new-preference"), null, byId("add"));
  load();
})();
