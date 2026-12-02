"use strict";

(() => {
  const state = {
    token: null,
    catalog: null,
    filter: "all",
    query: "",
    activeMenuId: null,
    renameTargetId: null,
    toastTimer: null,
  };

  const els = {
    totalCount: document.getElementById("total-count"),
    workspaceLinks: document.getElementById("workspace-links"),
    refreshButton: document.getElementById("refresh-button"),
    filterPills: Array.from(document.querySelectorAll(".filter-pill")),
    searchInput: document.getElementById("search-input"),
    errorBanner: document.getElementById("error-banner"),
    errorMessage: document.getElementById("error-message"),
    retryButton: document.getElementById("retry-button"),
    catalogRoot: document.getElementById("catalog-root"),
    actionMenu: document.getElementById("action-menu"),
    renameDialog: document.getElementById("rename-dialog"),
    renameForm: document.getElementById("rename-form"),
    renameTitleInput: document.getElementById("rename-title-input"),
    renameSummaryInput: document.getElementById("rename-summary-input"),
    renameCancel: document.getElementById("rename-cancel"),
    toast: document.getElementById("toast"),
  };

  function showToast(message) {
    if (state.toastTimer) clearTimeout(state.toastTimer);
    els.toast.textContent = message;
    els.toast.hidden = false;
    state.toastTimer = setTimeout(() => {
      els.toast.hidden = true;
    }, 2200);
  }

  function showError(message) {
    if (!message) {
      els.errorBanner.hidden = true;
      els.errorMessage.textContent = "";
      return;
    }
    els.errorMessage.textContent = message;
    els.errorBanner.hidden = false;
  }

  function relativeTime(isoString) {
    if (!isoString) return "";
    const parsed = Date.parse(isoString);
    if (Number.isNaN(parsed)) return "";
    const deltaSeconds = Math.max(0, Math.floor((Date.now() - parsed) / 1000));
    if (deltaSeconds < 60) return "just now";
    const minutes = Math.floor(deltaSeconds / 60);
    if (minutes < 60) return `${minutes}m ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours}h ago`;
    const days = Math.floor(hours / 24);
    if (days < 30) return `${days}d ago`;
    const date = new Date(parsed);
    return date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
  }

  async function ensureToken() {
    if (state.token) return state.token;
    const response = await fetch("/api/config", { cache: "no-store" });
    if (!response.ok) throw new Error("Unable to initialize session token.");
    const data = await response.json();
    state.token = data.token;
    return state.token;
  }

  async function mutate(endpoint, payload) {
    const token = await ensureToken();
    const response = await fetch(endpoint, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Directory-Token": token,
      },
      body: JSON.stringify(payload),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 403) state.token = null;
      throw new Error(data.error || "Action failed.");
    }
    return data;
  }

  async function loadCatalog({ fresh = false } = {}) {
    els.refreshButton.disabled = true;
    els.refreshButton.textContent = fresh ? "Refreshing…" : "Loading…";
    try {
      await ensureToken();
      const response = await fetch(fresh ? "/api/catalog?fresh=1" : "/api/catalog", { cache: "no-store" });
      if (!response.ok) throw new Error(`Catalog unavailable (${response.status}).`);
      state.catalog = await response.json();
      showError("");
      render();
    } catch (error) {
      showError(error.message || "Could not load applications.");
    } finally {
      els.refreshButton.disabled = false;
      els.refreshButton.textContent = "Refresh";
    }
  }

  function allItems() {
    if (!state.catalog) return [];
    return [
      ...state.catalog.pinned,
      ...state.catalog.active,
      ...state.catalog.documents,
      ...state.catalog.inactive,
    ];
  }

  function findItem(id) {
    return allItems().find((item) => item.id === id) || null;
  }

  function matchesFilters(item) {
    if (state.filter !== "all" && item.source !== state.filter) return false;
    const q = state.query.trim().toLowerCase();
    if (!q) return true;
    const haystack = [
      item.title,
      item.original_title || "",
      item.summary || "",
      item.path_display || "",
      item.source_label || "",
      item.id || "",
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  }

  function renderWorkspaceLinks() {
    els.workspaceLinks.textContent = "";
    const links = (state.catalog && state.catalog.workspace_links) || {};
    const entries = [];
    if (links.status_url) entries.push({ label: "Status", href: links.status_url });
    if (links.ribbon_field_url) entries.push({ label: "Ribbon Field", href: links.ribbon_field_url });
    for (const entry of entries) {
      const a = document.createElement("a");
      a.className = "workspace-link";
      a.href = entry.href;
      a.textContent = entry.label;
      els.workspaceLinks.appendChild(a);
    }
  }

  function buildRow(item, { inactive = false } = {}) {
    const li = document.createElement("li");
    li.className = inactive ? "app-row app-row--inactive" : "app-row";
    li.dataset.appId = item.id;

    const link = document.createElement("a");
    link.className = "app-link";
    link.href = item.url;
    link.addEventListener("click", () => {
      // Best-effort non-blocking open recording for external/443 apps; /open/<id> records server-side.
      if (!item.url.startsWith("/open/")) {
        mutate("/api/open", { id: item.id }).catch(() => {});
      }
    });

    const gutter = document.createElement("span");
    gutter.className = "status-gutter";
    const dot = document.createElement("span");
    dot.className = `status-dot status-dot--${item.availability || "offline"}`;
    dot.title = item.availability === "offline" ? "Offline" : item.source_label;
    gutter.appendChild(dot);

    const body = document.createElement("div");
    body.className = "app-body";

    const titleLine = document.createElement("div");
    titleLine.className = "app-title-line";
    const title = document.createElement("span");
    title.className = "app-title";
    title.textContent = item.title;
    title.title = item.title;
    titleLine.appendChild(title);

    const cue = item.last_opened_at
      ? relativeTime(item.last_opened_at)
      : item.updated_at
        ? relativeTime(item.updated_at)
        : item.availability === "offline"
          ? "Offline"
          : "";
    if (cue) {
      const usage = document.createElement("span");
      usage.className = "app-usage";
      usage.textContent = cue;
      titleLine.appendChild(usage);
    }

    const meta = document.createElement("div");
    meta.className = "app-meta";
    const pathSpan = document.createElement("span");
    pathSpan.className = "app-path";
    pathSpan.textContent = item.path_display || item.source_label;
    meta.appendChild(pathSpan);

    const detail = item.summary
      ? item.summary
      : item.archived
        ? "Archived"
        : item.availability === "offline"
          ? "Unreachable"
          : item.source_label;
    if (detail && detail !== item.path_display) {
      const sep = document.createElement("span");
      sep.className = "app-sep";
      sep.textContent = "·";
      meta.appendChild(sep);
      meta.appendChild(document.createTextNode(detail));
    }

    body.appendChild(titleLine);
    body.appendChild(meta);
    link.appendChild(gutter);
    link.appendChild(body);
    li.appendChild(link);

    const actions = document.createElement("div");
    actions.className = "row-actions";

    if (!inactive) {
      const pinBtn = document.createElement("button");
      pinBtn.type = "button";
      pinBtn.className = "icon-button";
      pinBtn.setAttribute("aria-pressed", String(Boolean(item.pinned)));
      pinBtn.setAttribute("aria-label", item.pinned ? `Unpin ${item.title}` : `Pin ${item.title}`);
      pinBtn.title = item.pinned ? "Unpin" : "Pin to top";
      pinBtn.textContent = item.pinned ? "★" : "☆";
      pinBtn.addEventListener("click", async (event) => {
        event.stopPropagation();
        try {
          await mutate("/api/pin", { id: item.id, pinned: !item.pinned });
          showToast(item.pinned ? "Unpinned" : "Pinned to top");
          await loadCatalog();
        } catch (error) {
          showError(error.message);
        }
      });
      actions.appendChild(pinBtn);
    }

    const moreBtn = document.createElement("button");
    moreBtn.type = "button";
    moreBtn.className = "icon-button";
    moreBtn.setAttribute("aria-haspopup", "menu");
    moreBtn.setAttribute("aria-expanded", String(state.activeMenuId === item.id));
    moreBtn.setAttribute("aria-label", `Actions for ${item.title}`);
    moreBtn.textContent = "⋯";
    moreBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      openActionMenu(item, moreBtn);
    });
    actions.appendChild(moreBtn);

    li.appendChild(actions);
    return li;
  }

  function buildSection(title, items) {
    if (!items.length) return null;
    const section = document.createElement("section");
    section.className = "catalog-section";
    const header = document.createElement("div");
    header.className = "section-header";
    const h2 = document.createElement("h2");
    h2.className = "section-title";
    h2.textContent = title;
    const count = document.createElement("span");
    count.className = "section-count";
    count.textContent = String(items.length);
    header.appendChild(h2);
    header.appendChild(count);

    const list = document.createElement("ul");
    list.className = "app-list";
    for (const item of items) {
      list.appendChild(buildRow(item));
    }
    section.appendChild(header);
    section.appendChild(list);
    return section;
  }

  function render() {
    if (!state.catalog) return;
    renderWorkspaceLinks();

    const pinned = state.catalog.pinned.filter(matchesFilters);
    const active = state.catalog.active.filter(matchesFilters);
    const documents = state.catalog.documents.filter(matchesFilters);
    const inactive = state.catalog.inactive.filter(matchesFilters);

    const visibleCount = pinned.length + active.length + documents.length;
    els.totalCount.textContent = String(visibleCount);

    els.catalogRoot.textContent = "";
    const fragment = document.createDocumentFragment();

    const pinnedSection = buildSection("Pinned", pinned);
    if (pinnedSection) fragment.appendChild(pinnedSection);

    const activeSection = buildSection("Active", active);
    if (activeSection) fragment.appendChild(activeSection);

    const docSection = buildSection("From Status", documents);
    if (docSection) fragment.appendChild(docSection);

    if (inactive.length) {
      const details = document.createElement("details");
      details.className = "inactive-disclosure";
      if (state.query.trim()) details.open = true;
      const summary = document.createElement("summary");
      summary.className = "inactive-summary";
      const chevron = document.createElement("span");
      chevron.className = "inactive-chevron";
      chevron.textContent = "▸";
      summary.appendChild(chevron);
      summary.appendChild(document.createTextNode(`Offline and archived (${inactive.length})`));
      const list = document.createElement("ul");
      list.className = "app-list";
      for (const item of inactive) {
        list.appendChild(buildRow(item, { inactive: true }));
      }
      details.appendChild(summary);
      details.appendChild(list);
      fragment.appendChild(details);
    }

    if (!visibleCount && !inactive.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      if (state.query.trim() || state.filter !== "all") {
        const strong = document.createElement("strong");
        strong.textContent = "No matching applications";
        empty.appendChild(strong);
        empty.appendChild(document.createTextNode("Clear the filter or search query to see all applications."));
      } else {
        const strong = document.createElement("strong");
        strong.textContent = "No applications yet";
        empty.appendChild(strong);
        empty.appendChild(document.createTextNode("Publish a static app with "));
        const code = document.createElement("code");
        code.textContent = "personal-applications publish <id> <path>";
        empty.appendChild(code);
      }
      fragment.appendChild(empty);
    }

    els.catalogRoot.appendChild(fragment);
  }

  function closeActionMenu() {
    state.activeMenuId = null;
    els.actionMenu.hidden = true;
    els.actionMenu.textContent = "";
    document.querySelectorAll('.icon-button[aria-expanded="true"]').forEach((btn) => {
      btn.setAttribute("aria-expanded", "false");
    });
  }

  function addMenuItem(label, handler, { danger = false } = {}) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = danger ? "menu-item menu-item--danger" : "menu-item";
    btn.setAttribute("role", "menuitem");
    btn.textContent = label;
    btn.addEventListener("click", async () => {
      closeActionMenu();
      await handler();
    });
    els.actionMenu.appendChild(btn);
  }

  function openActionMenu(item, anchor) {
    if (state.activeMenuId === item.id) {
      closeActionMenu();
      return;
    }
    closeActionMenu();
    state.activeMenuId = item.id;
    anchor.setAttribute("aria-expanded", "true");

    if (!item.archived && item.availability !== "offline") {
      addMenuItem(item.pinned ? "Unpin" : "Pin to top", async () => {
        await mutate("/api/pin", { id: item.id, pinned: !item.pinned });
        showToast(item.pinned ? "Unpinned" : "Pinned to top");
        await loadCatalog();
      });
    }

    if (item.source === "hosted" && item.direct_url) {
      addMenuItem("Open direct (PWA install)", async () => {
        window.open(item.direct_url, "_blank", "noopener");
      });
    }

    if (item.promotable) {
      addMenuItem("Promote to host (:8447)", async () => {
        try {
          await mutate("/api/promote", { id: item.id, pin: true });
          showToast("Promoted to hosted apps");
          await loadCatalog();
        } catch (error) {
          showError(error.message);
        }
      });
    }

    addMenuItem("Rename…", async () => {
      openRenameDialog(item);
    });

    addMenuItem("Copy link", async () => {
      const absolute = new URL(item.direct_url || item.url, window.location.origin).href;
      try {
        await navigator.clipboard.writeText(absolute);
        showToast("Link copied");
      } catch {
        showToast(absolute);
      }
    });

    const divider = document.createElement("div");
    divider.className = "menu-divider";
    els.actionMenu.appendChild(divider);

    addMenuItem(
      item.archived ? "Restore" : "Archive",
      async () => {
        await mutate("/api/archive", { id: item.id, archived: !item.archived });
        showToast(item.archived ? "Restored" : "Archived");
        await loadCatalog();
      },
      { danger: !item.archived }
    );

    const rect = anchor.getBoundingClientRect();
    els.actionMenu.hidden = false;
    const menuWidth = els.actionMenu.offsetWidth || 196;
    const menuHeight = els.actionMenu.offsetHeight || 180;
    const left = Math.max(12, Math.min(window.innerWidth - menuWidth - 12, rect.right - menuWidth));
    const top =
      rect.bottom + menuHeight + 12 > window.innerHeight
        ? Math.max(12, rect.top - menuHeight - 6)
        : rect.bottom + 6;
    els.actionMenu.style.left = `${left}px`;
    els.actionMenu.style.top = `${top}px`;
  }

  function openRenameDialog(item) {
    state.renameTargetId = item.id;
    els.renameTitleInput.value = item.title || "";
    els.renameSummaryInput.value = item.summary || "";
    els.renameDialog.hidden = false;
    els.renameTitleInput.focus();
    els.renameTitleInput.select();
  }

  function closeRenameDialog() {
    state.renameTargetId = null;
    els.renameDialog.hidden = true;
  }

  // Event bindings
  els.refreshButton.addEventListener("click", () => loadCatalog({ fresh: true }));
  els.retryButton.addEventListener("click", () => loadCatalog({ fresh: true }));

  els.filterPills.forEach((pill) => {
    pill.addEventListener("click", () => {
      state.filter = pill.dataset.filter || "all";
      els.filterPills.forEach((other) => {
        other.setAttribute("aria-pressed", String(other === pill));
      });
      render();
    });
  });

  els.searchInput.addEventListener("input", () => {
    state.query = els.searchInput.value;
    render();
  });

  els.searchInput.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      els.searchInput.value = "";
      state.query = "";
      els.searchInput.blur();
      render();
    }
  });

  els.renameCancel.addEventListener("click", closeRenameDialog);
  els.renameDialog.addEventListener("click", (event) => {
    if (event.target === els.renameDialog) closeRenameDialog();
  });
  els.renameForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!state.renameTargetId) return;
    const targetId = state.renameTargetId;
    try {
      await mutate("/api/rename", {
        id: targetId,
        title: els.renameTitleInput.value,
        summary: els.renameSummaryInput.value,
      });
      closeRenameDialog();
      showToast("Updated");
      await loadCatalog();
    } catch (error) {
      showError(error.message);
    }
  });

  document.addEventListener("click", (event) => {
    if (!els.actionMenu.hidden && !els.actionMenu.contains(event.target)) {
      closeActionMenu();
    }
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      closeActionMenu();
      closeRenameDialog();
    }
  });

  // Register lightweight PWA service worker when running on secure origin or localhost.
  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/service-worker.js").catch(() => {});
  }

  loadCatalog();
})();
