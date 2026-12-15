"use strict";

/* Operations: live accounting and control of LaunchAgents, applications and published pages. */
(() => {
  const display = document.getElementById("display-preference");
  function preference() {
    try {
      return document.cookie.match(/(?:^|;\s*)app_display=(standard|eink)(?:;|$)/)?.[1] || "auto";
    } catch { return "auto"; }
  }
  display.value = preference();
  window.addEventListener("pageshow", () => { display.value = preference(); });
  display.addEventListener("change", () => {
    const age = display.value === "auto" ? 0 : 31536000;
    const secure = location.protocol === "https:" ? "; Secure" : "";
    try {
      document.cookie = `app_display=${display.value}; Path=/; Max-Age=${age}; SameSite=Strict${secure}`;
    } catch { /* Check the stored value below. */ }
    if (preference() !== display.value) {
      display.value = preference();
      showToast("Allow cookies to save this display.");
      return;
    }
    const sheet = document.querySelector('link[href*="/sdk/display.css"]');
    if (sheet) sheet.href = "/sdk/display.css?application=personal-applications&mode=" + display.value;
  });

  const STOP_CONFIRM_MS = 4000;
  const SETTLE_MS = 1500;
  const SELF_RESTART_MS = 4000;
  const SVG_NS = "http://www.w3.org/2000/svg";

  const state = {
    token: null,
    inventory: null,
    compliance: null,
    complianceError: null,
    complianceLoading: false,
    tab: "jobs",
    filter: "",
    open: new Set(),
    logs: new Map(),
    busy: new Set(),
    confirming: null,
    confirmTimer: null,
    toastTimer: null,
    loading: false,
  };

  const els = {
    refresh: document.getElementById("refresh-button"),
    tabs: {jobs: document.getElementById("tab-jobs"), applications: document.getElementById("tab-applications")},
    panels: {jobs: document.getElementById("panel-jobs"), applications: document.getElementById("panel-applications")},
    counts: {jobs: document.getElementById("count-jobs"), applications: document.getElementById("count-applications")},
    filter: document.getElementById("filter-input"),
    summary: document.getElementById("summary"),
    banner: document.getElementById("error-banner"),
    bannerMessage: document.getElementById("error-message"),
    retry: document.getElementById("retry-button"),
    footnote: document.getElementById("footnote"),
    toast: document.getElementById("toast"),
  };

  const KIND_GROUPS = [
    ["daemon", "Services"],
    ["scheduled", "Scheduled"],
    ["on_demand", "On demand"],
  ];
  const APPLICATION_GROUPS = [
    ["service", "Services"],
    ["static", "Pages"],
    ["artifact", "Artifacts"],
    ["local", "No web interface"],
  ];
  const STATE_ORDER = {failed: 0, stopped: 1, running: 2, scheduled: 3, idle: 4};
  const ACTION_LABELS = {run: "Run now", restart: "Restart", stop: "Stop", resume: "Resume"};
  const HEALTH_LABELS = {reachable: "Reachable", unreachable: "Unreachable", hosted: "Hosted", none: ""};

  /* ---------- Small helpers ---------- */

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function chevron() {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "record-chevron");
    const path = document.createElementNS(SVG_NS, "path");
    path.setAttribute("d", "M6 3l5 5-5 5");
    svg.appendChild(path);
    return svg;
  }

  function relativeTime(iso) {
    if (!iso) return "Never";
    const then = new Date(iso);
    if (Number.isNaN(then.getTime())) return "Never";
    const seconds = Math.round((Date.now() - then.getTime()) / 1000);
    if (seconds < 60) return "Just now";
    const minutes = Math.round(seconds / 60);
    if (minutes < 60) return `${minutes} min ago`;
    const hours = Math.round(minutes / 60);
    if (hours < 24) return `${hours} h ago`;
    const days = Math.round(hours / 24);
    if (days < 31) return days === 1 ? "Yesterday" : `${days} days ago`;
    return then.toLocaleDateString(undefined, {month: "short", day: "numeric", year: "numeric"});
  }

  function formatDate(isoDate) {
    if (!isoDate) return "";
    const [year, month, day] = isoDate.split("-").map(Number);
    return new Date(year, month - 1, day).toLocaleDateString(undefined, {month: "short", day: "numeric"});
  }

  function homePath(path) {
    return (path || "").replace(/^\/Users\/[^/]+/, "~");
  }

  function showToast(message) {
    clearTimeout(state.toastTimer);
    els.toast.textContent = message;
    els.toast.hidden = false;
    state.toastTimer = setTimeout(() => { els.toast.hidden = true; }, 3200);
  }

  function showError(message) {
    els.bannerMessage.textContent = message;
    els.banner.hidden = !message;
  }

  /* ---------- Data ---------- */

  async function ensureToken() {
    if (state.token) return state.token;
    const response = await fetch("/api/config", {cache: "no-store"});
    if (!response.ok) throw new Error("Unable to start a session; reload the page.");
    state.token = (await response.json()).token;
    return state.token;
  }

  async function loadInventory() {
    if (state.loading) return;
    state.loading = true;
    els.refresh.setAttribute("aria-busy", "true");
    try {
      const response = await fetch("/api/operations/inventory", {cache: "no-store"});
      if (!response.ok) throw new Error(`The inventory could not be read (${response.status}).`);
      state.inventory = await response.json();
      showError("");
      render();
    } catch (error) {
      showError(error.message || "The inventory could not be read.");
    } finally {
      state.loading = false;
      els.refresh.removeAttribute("aria-busy");
      els.panels.jobs.removeAttribute("aria-busy");
    }
  }

  async function loadCompliance() {
    if (state.complianceLoading) return;
    state.complianceLoading = true;
    state.complianceError = null;
    render();
    try {
      const response = await fetch("/api/operations/compliance", {cache: "no-store"});
      if (!response.ok) throw new Error(`The check could not run (${response.status}).`);
      const result = await response.json();
      state.compliance = result;
      state.complianceError = result.error || null;
    } catch (error) {
      state.complianceError = error.message || "The check could not run.";
    } finally {
      state.complianceLoading = false;
      render();
    }
  }

  function refreshAll() {
    state.logs.clear();
    loadInventory();
    loadCompliance();
  }

  async function control(job, action) {
    const key = job.label;
    if (state.busy.has(key)) return;
    state.busy.add(key);
    render();
    try {
      const token = await ensureToken();
      const response = await fetch("/api/operations/jobs/control", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Directory-Token": token},
        body: JSON.stringify({label: job.label, action}),
      });
      const payload = await response.json().catch(() => ({}));
      if (response.status === 403 && /Refresh/.test(payload.error || "")) state.token = null;
      if (!response.ok) throw new Error(payload.error || `${ACTION_LABELS[action]} failed (${response.status}).`);
      if (payload.deferred) {
        showToast("Restarting Applications…");
        setTimeout(() => window.location.reload(), SELF_RESTART_MS);
        return;
      }
      replaceJob(payload.job);
      showToast(`${job.name}: ${payload.job.state_label}`);
      setTimeout(loadInventory, SETTLE_MS);
    } catch (error) {
      showToast(error.message || "The action failed.");
    } finally {
      state.busy.delete(key);
      render();
    }
  }

  function replaceJob(updated) {
    if (!state.inventory || !updated) return;
    const index = state.inventory.jobs.findIndex((job) => job.label === updated.label);
    if (index >= 0) {
      const previous = state.inventory.jobs[index];
      state.inventory.jobs[index] = {...updated, ports: previous.ports, application_ids: previous.application_ids};
    }
  }

  async function loadLog(job) {
    state.logs.set(job.label, {loading: true, lines: []});
    render();
    try {
      const response = await fetch(`/api/operations/jobs/${encodeURIComponent(job.label)}/log`, {cache: "no-store"});
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error || "The log could not be read.");
      state.logs.set(job.label, {loading: false, lines: payload.lines, path: payload.path});
    } catch (error) {
      state.logs.set(job.label, {loading: false, lines: [], error: error.message});
    }
    render();
  }

  /* ---------- Filtering ---------- */

  function matches(values) {
    if (!state.filter) return true;
    const haystack = values.filter(Boolean).join(" ").toLowerCase();
    return state.filter.split(/\s+/).every((term) => haystack.includes(term));
  }

  function jobMatches(job) {
    return matches([job.name, job.label, job.cadence, job.state_label, job.project_path,
      job.language_model && job.language_model.summary, (job.application_ids || []).join(" ")]);
  }

  function applicationMatches(application) {
    return matches([application.title, application.id, application.kind, application.source_label,
      application.repository, application.source_path, HEALTH_LABELS[application.health]]);
  }

  /* ---------- Rendering: shared ---------- */

  function record(key, summaryChildren, buildDetail, {dimmed = false} = {}) {
    const details = element("details", "record");
    if (dimmed) details.classList.add("record--dimmed");
    details.dataset.key = key;
    details.open = state.open.has(key);
    const summary = element("summary", "record-summary");
    for (const child of summaryChildren) summary.appendChild(child);
    summary.appendChild(chevron());
    details.appendChild(summary);
    details.addEventListener("toggle", () => {
      if (details.open) {
        state.open.add(key);
        if (!details.querySelector(".record-detail")) details.appendChild(buildDetail());
      } else {
        state.open.delete(key);
      }
    });
    if (details.open) details.appendChild(buildDetail());
    return details;
  }

  function facts(rows) {
    const list = element("dl", "facts");
    for (const [term, value, options = {}] of rows) {
      if (value === null || value === undefined || value === "" || (Array.isArray(value) && !value.length)) continue;
      const row = element("div", "fact");
      row.appendChild(element("dt", "fact-term", term));
      const description = element("dd", `fact-value${options.path ? " fact-value--path" : ""}`);
      if (value instanceof Node) description.appendChild(value);
      else description.textContent = String(value);
      row.appendChild(description);
      list.appendChild(row);
    }
    return list;
  }

  function group(title, count, records, {collapsible = false, columns = []} = {}) {
    if (!records.length) return null;
    if (collapsible) {
      const disclosure = element("details", "group group--secondary");
      const summary = element("summary", "group-summary");
      summary.appendChild(element("span", "group-title", title));
      summary.appendChild(element("span", "group-count", count));
      disclosure.appendChild(summary);
      const list = element("div", "record-list");
      records.forEach((node) => list.appendChild(node));
      disclosure.appendChild(list);
      if (state.filter) disclosure.open = true;
      return disclosure;
    }
    const section = element("section", "group");
    if (title === "Needs attention") section.classList.add("group--attention");
    const heading = element("h2", "group-heading");
    const name = element("span", "group-name");
    name.appendChild(element("span", "group-title", title));
    name.appendChild(element("span", "group-count", count));
    heading.appendChild(name);
    for (const label of columns) {
      const column = element("span", "column-label", label);
      column.setAttribute("aria-hidden", "true");
      heading.appendChild(column);
    }
    section.appendChild(heading);
    const list = element("div", "record-list");
    records.forEach((node) => list.appendChild(node));
    section.appendChild(list);
    return section;
  }

  function statusDot(tone) {
    const dot = element("span", `status-dot status-dot--${tone}`);
    dot.setAttribute("aria-hidden", "true");
    return dot;
  }

  /* ---------- Rendering: jobs ---------- */

  function jobRecord(job) {
    const identity = element("span", "record-identity");
    identity.appendChild(element("span", "record-name", job.name));
    const secondary = element("span", "record-secondary");
    secondary.appendChild(element("span", "record-secondary-label", job.label));
    const compact = [];
    if (job.state !== "scheduled") compact.push(shortState(job));
    if (job.kind !== "daemon" || job.cadence !== "Always on") compact.push(job.cadence);
    if (job.language_model && job.language_model.summary) compact.push(job.language_model.summary);
    secondary.appendChild(element("span", "record-secondary-compact", compact.join(" · ")));
    identity.appendChild(secondary);

    const stateCell = element("span", `record-cell record-state record-state--${job.state}`, shortState(job));
    const cadence = element("span", "record-cell record-cadence", job.cadence);
    const model = element("span", "record-cell record-model");
    if (job.language_model && job.language_model.summary) {
      model.textContent = job.language_model.summary;
    } else {
      model.title = "No language model configuration detected";
    }
    const node = record(`job:${job.label}`, [statusDot(job.state), identity, stateCell, cadence, model],
      () => jobDetail(job), {dimmed: job.ownership !== "user"});
    node.classList.add(`record--${job.state}`);
    return node;
  }

  function shortState(job) {
    return job.state === "running" ? "Running" : job.state_label;
  }

  function jobDetail(job) {
    const detail = element("div", "record-detail");
    const lastExit = job.last_exit_code !== null && job.last_exit_code !== undefined
      ? String(job.last_exit_code) : (job.last_signal || "");
    const applications = (job.application_ids || []).map((id) => {
      const application = (state.inventory.applications || []).find((item) => item.id === id);
      return application ? application.title : id;
    }).join(", ");
    const actions = element("div", "record-actions");
    if (job.protected) {
      actions.appendChild(element("span", "record-note", "Protected core service: restart only"));
    } else if (job.ownership !== "user") {
      actions.appendChild(element("span", "record-note", "Third-party job: read only"));
    }
    for (const action of job.actions || []) {
      const confirming = state.confirming === `${job.label}:${action}`;
      const button = element("button", "action-button",
        confirming ? "Confirm stop" : ACTION_LABELS[action]);
      button.type = "button";
      if (action === "stop") button.classList.add("action-button--critical");
      if (confirming) button.classList.add("action-button--confirm");
      if (state.busy.has(job.label)) button.disabled = true;
      button.addEventListener("click", () => onAction(job, action));
      actions.appendChild(button);
    }
    if (job.log_path) {
      const logState = state.logs.get(job.label);
      const button = element("button", "action-button",
        logState ? "Reload log" : "Show log");
      button.type = "button";
      button.addEventListener("click", () => loadLog(job));
      actions.appendChild(button);
    }
    detail.appendChild(actions);
    detail.appendChild(facts([
      ["Label", job.label, {path: true}],
      ["Process", job.pid ? `PID ${job.pid}` : ""],
      ["Last exit", lastExit],
      ["Runs", job.runs],
      ["Serves", [applications, (job.ports || []).map((port) => `:${port}`).join(" ")].filter(Boolean).join(" · ")],
      ["Project", homePath(job.project_path), {path: true}],
      ["Program", homePath([job.program, ...(job.arguments || [])].join(" ")), {path: true}],
      ["Definition", homePath(job.plist_target || job.plist_path), {path: true}],
      ["Log", homePath(job.log_path), {path: true}],
      ["Model", modelFacts(job)],
    ]));


    const logState = state.logs.get(job.label);
    if (logState) {
      const text = logState.loading ? "Reading…"
        : logState.error ? logState.error
          : logState.lines.length ? logState.lines.join("\n") : "The log is empty.";
      const log = element("pre", "log-tail", text);
      log.setAttribute("aria-label", `Last lines of ${job.name} log`);
      detail.appendChild(log);
      requestAnimationFrame(() => { log.scrollTop = log.scrollHeight; });
    }
    return detail;
  }

  function modelFacts(job) {
    const configurations = (job.language_model && job.language_model.configurations) || [];
    if (!configurations.length) return job.ownership === "user" ? "None detected" : "";
    const list = element("ul", "model-list");
    for (const item of configurations) {
      const row = element("li", "model-item");
      row.appendChild(element("span", "model-value", item.value));
      row.appendChild(element("span", "model-source", `${item.name} · ${item.source}`));
      list.appendChild(row);
    }
    return list;
  }

  function onAction(job, action) {
    if (action === "stop") {
      const key = `${job.label}:${action}`;
      if (state.confirming !== key) {
        state.confirming = key;
        clearTimeout(state.confirmTimer);
        state.confirmTimer = setTimeout(() => { state.confirming = null; render(); }, STOP_CONFIRM_MS);
        render();
        return;
      }
      state.confirming = null;
      clearTimeout(state.confirmTimer);
    }
    control(job, action);
  }

  function sortJobs(jobs) {
    return jobs.slice().sort((left, right) =>
      (STATE_ORDER[left.state] ?? 9) - (STATE_ORDER[right.state] ?? 9) || left.name.localeCompare(right.name));
  }

  function renderJobs() {
    const panel = els.panels.jobs;
    const jobs = state.inventory.jobs.filter(jobMatches);
    const own = jobs.filter((job) => job.ownership === "user");
    const thirdParty = jobs.filter((job) => job.ownership !== "user");
    const columns = ["State", "Schedule", "Model"];
    const fragment = document.createDocumentFragment();
    const flagged = (job) => job.state === "failed" || job.state === "stopped";
    const sections = [["Needs attention", sortJobs(own.filter(flagged))]];
    for (const [kind, title] of KIND_GROUPS) {
      sections.push([title, sortJobs(own.filter((job) => job.kind === kind && !flagged(job)))]);
    }
    let labelled = false;
    for (const [title, members] of sections) {
      const section = group(title, members.length, members.map(jobRecord), {columns: labelled ? [] : columns});
      if (section) { fragment.appendChild(section); labelled = true; }
    }
    const vendor = group("Third-party", thirdParty.length, sortJobs(thirdParty).map(jobRecord), {collapsible: true});
    if (vendor) fragment.appendChild(vendor);
    if (!jobs.length) fragment.appendChild(element("p", "panel-placeholder", "No jobs match the filter."));
    panel.replaceChildren(fragment);
  }

  /* ---------- Rendering: applications ---------- */

  function complianceFor(application) {
    if (!state.compliance) return null;
    return state.compliance.reports.find((report) =>
      (application.repository && report.path === application.repository)
      || (report.launcher_ids || []).includes(application.id)) || null;
  }

  function complianceCell(application) {
    const cell = element("span", "record-cell record-compliance");
    const report = complianceFor(application);
    if (!report) {
      if (state.complianceLoading && application.repository) cell.textContent = "Checking…";
      cell.classList.add("record-compliance--none");
      if (!application.repository) cell.title = "Not an application repository";
      return cell;
    }
    const problems = report.checks.filter((check) => check.status === "FAIL" || check.status === "WARN");
    cell.classList.add(`record-compliance--${report.status.toLowerCase()}`);
    cell.textContent = report.status === "PASS" ? "Done"
      : `${report.status === "FAIL" ? "Fails" : "Warns"}: ${problems.map((check) => check.name).join(", ")}`;
    return cell;
  }

  function applicationIcon(application) {
    const icon = element("span", "row-icon");
    icon.setAttribute("aria-hidden", "true");
    if (application.icon_url) {
      const image = element("img");
      image.alt = "";
      image.loading = "lazy";
      image.decoding = "async";
      image.src = application.icon_url.includes("?") ? `${application.icon_url}&fallback=tile` : `${application.icon_url}?fallback=tile`;
      image.addEventListener("error", () => image.remove());
      icon.appendChild(image);
    }
    icon.dataset.monogram = (application.title || "?").trim().charAt(0).toUpperCase();
    return icon;
  }

  function projectShortPath(path) {
    return (path || "").replace(/^\/opt\/projects\//, "");
  }

  function applicationSecondary(application) {
    const parts = [];
    if (application.kind === "artifact" && application.expires_on) {
      parts.push(`${application.expired ? "Expired" : "Expires"} ${formatDate(application.expires_on)}`);
    } else if (application.kind === "static" || application.kind === "local") {
      parts.push(projectShortPath(application.repository || application.source_path) || application.source_label);
    } else {
      parts.push(application.source_label.replace(/ service$/, ""));
    }
    if (application.port) parts.push(`:${application.port}`);
    return parts.join(" · ");
  }

  function applicationRecord(application) {
    const identity = element("span", "record-identity");
    identity.appendChild(element("span", "record-name", application.title));
    const secondary = element("span", "record-secondary");
    secondary.appendChild(element("span", null, applicationSecondary(application)));
    if (application.kind !== "local") {
      secondary.appendChild(element("span", "record-secondary-opened", ` · opened ${relativeTime(application.last_opened_at).toLowerCase()}`));
    }
    identity.appendChild(secondary);
    const tone = application.health === "unreachable" ? "failed"
      : application.health === "none" ? "idle" : "running";
    const health = element("span", `record-cell record-health record-health--${application.health}`,
      HEALTH_LABELS[application.health]);
    const opened = element("span", "record-cell record-opened",
      application.kind === "local" ? "" : relativeTime(application.last_opened_at));
    return record(`application:${application.id}`,
      [statusDot(tone), applicationIcon(application), identity, health, opened, complianceCell(application)],
      () => applicationDetail(application), {dimmed: application.archived || application.expired});
  }

  function applicationDetail(application) {
    const detail = element("div", "record-detail");
    let address = "";
    if (application.url) {
      address = element("a", "fact-link", application.direct_url || application.url);
      address.href = application.url;
      if (/^https?:/.test(application.url)) { address.target = "_blank"; address.rel = "noopener"; }
    }
    if (application.url) {
      const actions = element("div", "record-actions");
      const open = element("a", "action-button", "Open");
      open.href = application.url;
      actions.appendChild(open);
      detail.appendChild(actions);
    }
    const jobs = element("span", "fact-jobs");
    for (const label of application.job_labels || []) {
      const job = state.inventory.jobs.find((item) => item.label === label);
      const link = element("button", "fact-job", job ? `${job.name} · ${shortState(job)}` : label);
      link.type = "button";
      link.addEventListener("click", () => revealJob(label));
      jobs.appendChild(link);
    }
    detail.appendChild(facts([
      ["Kind", application.source_label],
      ["Summary", application.summary],
      ["Address", address],
      ["Health", HEALTH_LABELS[application.health]],
      ["Last opened", application.last_opened_at
        ? `${new Date(application.last_opened_at).toLocaleString(undefined, {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"})} · ${application.open_count} opens` : "Never"],
      ["Expires", application.expires_on ? `${formatDate(application.expires_on)}${application.expired ? " (expired)" : ""}` : ""],
      ["State", [application.pinned && "Pinned", application.archived && "Archived"].filter(Boolean).join(", ")],
      ["Repository", homePath(application.repository), {path: true}],
      ["Source", application.repository ? "" : homePath(application.source_path), {path: true}],
      ["Jobs", jobs.childElementCount ? jobs : ""],
    ]));
    const report = complianceFor(application);
    if (report) {
      const findings = element("ul", "findings");
      const exceptions = report.checks.filter((check) => !["PASS", "SKIP"].includes(check.status));
      if (!exceptions.length) {
        const passed = report.checks.filter((check) => check.status === "PASS").length;
        findings.appendChild(element("li", "finding finding--summary", `All ${passed} applicable checks pass`));
      }
      for (const check of exceptions) {
        const row = element("li", `finding finding--${check.status.toLowerCase()}`);
        row.appendChild(element("span", "finding-status", check.status));
        row.appendChild(element("span", "finding-name", check.name));
        row.appendChild(element("span", "finding-detail", check.detail));
        findings.appendChild(row);
      }
      detail.appendChild(element("h3", "detail-heading", "Definition of done"));
      detail.appendChild(findings);
    }
    return detail;
  }

  function renderApplications() {
    const panel = els.panels.applications;
    const applications = state.inventory.applications.filter(applicationMatches);
    const current = applications.filter((item) => !item.archived && !item.expired);
    const retired = applications.filter((item) => item.archived || item.expired);
    const columns = ["Health", "Last opened", "Definition of done"];
    const fragment = document.createDocumentFragment();
    const unreachable = current.filter((item) => item.health === "unreachable")
      .sort((left, right) => left.title.localeCompare(right.title));
    const attention = group("Needs attention", unreachable.length, unreachable.map(applicationRecord), {columns});
    let labelled = Boolean(attention);
    if (attention) fragment.appendChild(attention);
    for (const [kind, title] of APPLICATION_GROUPS) {
      let members = current.filter((item) => item.kind === kind && item.health !== "unreachable");
      members = kind === "artifact"
        ? members.sort((left, right) => (left.expires_on || "").localeCompare(right.expires_on || ""))
        : members.sort((left, right) => (right.last_opened_at || "").localeCompare(left.last_opened_at || "")
          || left.title.localeCompare(right.title));
      const section = group(title, members.length, members.map(applicationRecord), {columns: labelled ? [] : columns});
      if (section) { fragment.appendChild(section); labelled = true; }
    }
    const archive = group("Archived and expired", retired.length, retired.map(applicationRecord), {collapsible: true});
    if (archive) fragment.appendChild(archive);
    if (!applications.length) fragment.appendChild(element("p", "panel-placeholder", "No applications match the filter."));
    panel.replaceChildren(fragment);
  }

  /* ---------- Rendering: page ---------- */

  function renderSummary() {
    const inventory = state.inventory;
    els.summary.replaceChildren();
    if (state.tab === "jobs") {
      const counts = inventory.counts.jobs;
      const parts = [["running", "running"], ["scheduled", "scheduled"], ["idle", "idle"], ["stopped", "stopped"], ["failed", "failed"]]
        .filter(([key]) => counts[key]).map(([key, label]) => [key, `${counts[key]} ${label}`]);
      parts.forEach(([key, text], index) => {
        if (index) els.summary.appendChild(document.createTextNode(" · "));
        els.summary.appendChild(element("span", `summary-part summary-part--${key}`, text));
      });
      const models = inventory.jobs.filter((job) => job.language_model && job.language_model.detected).length;
      if (models) els.summary.appendChild(document.createTextNode(` · ${models} with a language model`));
    } else {
      const unreachable = inventory.applications.filter((item) => item.health === "unreachable" && !item.archived && !item.expired).length;
      els.summary.appendChild(document.createTextNode(`${inventory.applications.length} applications`));
      if (unreachable) {
        els.summary.appendChild(document.createTextNode(" · "));
        els.summary.appendChild(element("span", "summary-part summary-part--failed", `${unreachable} unreachable`));
      }
      if (state.complianceLoading) {
        els.summary.appendChild(document.createTextNode(" · checking definition of done…"));
      } else if (state.complianceError) {
        els.summary.appendChild(element("span", "summary-part summary-part--failed", ` · ${state.complianceError}`));
      } else if (state.compliance) {
        const failing = state.compliance.reports.filter((report) => report.status === "FAIL").length;
        const warning = state.compliance.reports.filter((report) => report.status === "WARN").length;
        const text = failing || warning
          ? ` · ${failing} failing, ${warning} warning`
          : ` · all ${state.compliance.reports.length} repositories meet the definition of done`;
        els.summary.appendChild(element("span", `summary-part${failing ? " summary-part--failed" : ""}`, text));
      }
    }
  }

  function render() {
    for (const [name, tab] of Object.entries(els.tabs)) {
      const selected = name === state.tab;
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
      els.panels[name].hidden = !selected;
    }
    if (!state.inventory) return;
    const ownJobs = state.inventory.jobs.filter((job) => job.ownership === "user").length;
    els.counts.jobs.textContent = ownJobs;
    els.counts.applications.textContent = state.inventory.applications.length;
    const scrollY = window.scrollY;
    if (state.tab === "jobs") renderJobs(); else renderApplications();
    renderSummary();
    const time = new Date(state.inventory.generated_at).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit", second: "2-digit"});
    els.footnote.textContent = `Read live at ${time} from ${state.inventory.host}`;
    window.scrollTo(0, scrollY);
  }

  function selectTab(name, {focus = false} = {}) {
    state.tab = name;
    history.replaceState(null, "", `#${name}`);
    render();
    if (focus) els.tabs[name].focus();
  }

  function revealJob(label) {
    state.open.add(`job:${label}`);
    selectTab("jobs");
    const node = els.panels.jobs.querySelector(`[data-key="${CSS.escape(`job:${label}`)}"]`);
    if (node) {
      node.scrollIntoView({block: "center", behavior: "smooth"});
      node.querySelector("summary").focus({preventScroll: true});
    }
  }

  /* ---------- Events ---------- */

  els.refresh.addEventListener("click", refreshAll);
  els.retry.addEventListener("click", refreshAll);
  for (const [name, tab] of Object.entries(els.tabs)) {
    tab.addEventListener("click", () => selectTab(name));
    tab.addEventListener("keydown", (event) => {
      if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
        event.preventDefault();
        selectTab(name === "jobs" ? "applications" : "jobs", {focus: true});
      }
    });
  }
  els.filter.addEventListener("input", () => {
    state.filter = els.filter.value.trim().toLowerCase();
    render();
  });
  els.filter.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { els.filter.value = ""; state.filter = ""; render(); }
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && state.inventory) loadInventory();
  });

  const initial = window.location.hash.replace("#", "");
  if (initial === "applications") state.tab = "applications";
  render();
  loadInventory();
  loadCompliance();
})();
