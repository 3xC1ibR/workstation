"use strict";

(() => {
  const LONG_PRESS_MS = 480;
  const LONG_PRESS_SLOP = 10;
  /* Edge luminance bounds within about 1.3:1 of the dark card (#222225) and the light card (#ffffff). */
  const EDGE_DARK_LUMINANCE = 0.036;
  const EDGE_LIGHT_LUMINANCE = 0.76;
  const SVG_NS = "http://www.w3.org/2000/svg";
  const PHONE = window.matchMedia("(max-width: 640px)");

  const state = {
    token: null,
    catalog: null,
    notifications: null,
    items: new Map(),
    query: "",
    activeMenuId: null,
    menuAnchor: null,
    renameTargetId: null,
    toastTimer: null,
    press: null,
    suppressClick: false,
    inactiveOpen: false,
    lastPointer: "mouse",
  };

  const els = {
    launcher: document.getElementById("launcher"),
    totalCount: document.getElementById("total-count"),
    refreshButton: document.getElementById("refresh-button"),
    searchInput: document.getElementById("search-input"),
    errorBanner: document.getElementById("error-banner"),
    errorMessage: document.getElementById("error-message"),
    retryButton: document.getElementById("retry-button"),
    catalogRoot: document.getElementById("catalog-root"),
    scrim: document.getElementById("popover-scrim"),
    lift: document.getElementById("lifted-icon"),
    popover: document.getElementById("action-popover"),
    popoverHeader: document.getElementById("popover-header"),
    actionMenu: document.getElementById("action-menu"),
    renameDialog: document.getElementById("rename-dialog"),
    renameForm: document.getElementById("rename-form"),
    renameTitleInput: document.getElementById("rename-title-input"),
    renameSummaryInput: document.getElementById("rename-summary-input"),
    renameCancel: document.getElementById("rename-cancel"),
    toast: document.getElementById("toast"),
  };

  /* Small inline glyphs, drawn on a 16-unit grid. */
  const GLYPHS = {
    bell: [["path", {d:"M2 11h12l-2-3V6a4 4 0 0 0-8 0v2zM6 14h4"}]],
    more: [["circle", { cx: 3.5, cy: 8, r: 1.4 }], ["circle", { cx: 8, cy: 8, r: 1.4 }], ["circle", { cx: 12.5, cy: 8, r: 1.4 }]],
    pin: [["path", { d: "M6 2.5h4l-.5 4 2.5 2.5H4l2.5-2.5z" }], ["path", { d: "M8 9v4.5" }]],
    unpin: [["path", { d: "M6 2.5h4l-.5 4 2.5 2.5H4l2.5-2.5z" }], ["path", { d: "M8 9v4.5" }], ["path", { d: "M2.5 2.5l11 11" }]],
    install: [["path", { d: "M3 6H1.5v8h13V6H13M8 10V1M5 4l3-3 3 3" }]],
    direct: [["path", { d: "M6 3.5H3.5v9h9V10" }], ["path", { d: "M9 3h4v4" }], ["path", { d: "M13 3 7.5 8.5" }]],
    rename: [["path", { d: "M10.5 3 13 5.5 6 12.5H3.5V10z" }]],
    link: [["path", { d: "M7 9a2.5 2.5 0 0 0 3.5 0l2-2A2.5 2.5 0 0 0 9 3.5l-.75.75" }], ["path", { d: "M9 7a2.5 2.5 0 0 0-3.5 0l-2 2A2.5 2.5 0 0 0 7 12.5l.75-.75" }]],
    archive: [["path", { d: "M2.5 3.5h11v3h-11z" }], ["path", { d: "M3.5 6.5v6h9v-6" }], ["path", { d: "M6.5 9h3" }]],
    restore: [["path", { d: "M3 8a5 5 0 1 0 1.5-3.5" }], ["path", { d: "M3 2.5V5h2.5" }]],
    chevron: [["path", { d: "M3 6l5 5 5-5" }]],
  };

  function glyph(name, className) {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("viewBox", "0 0 16 16");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("focusable", "false");
    if (className) svg.setAttribute("class", className);
    for (const [tag, attrs] of GLYPHS[name]) {
      const node = document.createElementNS(SVG_NS, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
      svg.appendChild(node);
    }
    return svg;
  }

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

  /* Short label: the name part of a title.
     "Description | Brand" keeps the brand; "Name · Detail", "Name — Detail", "Name: Detail" keep the name. */
  function shortLabel(title) {
    let label = String(title || "").trim();
    if (label.includes(" | ")) {
      const parts = label.split(" | ").map((part) => part.trim()).filter(Boolean);
      label = parts[parts.length - 1] || label;
    }
    label = label.split(/\s+[·•—–]\s+|\s+-\s+|:\s+/)[0];
    label = label.replace(/\s*\([^)]*\)\s*$/, "").trim();
    return label || String(title || "").trim();
  }

  /* Monogram: a distinguishing number when the label has one, otherwise one or two initials. */
  function monogram(label) {
    const words = label.split(/\s+/).filter(Boolean);
    const number = words.find((word) => /^\d{2,4}$/.test(word));
    if (number) return number;
    const initial = (word) => {
      const match = word.match(/[\p{L}\p{N}]/u);
      return match ? match[0] : "";
    };
    const first = initial(words[0] || "");
    if (!first) return "·";
    if (/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u.test(first)) return first;
    const second = words.length > 1 ? initial(words[1]) : "";
    return (first + second).toUpperCase();
  }

  function buildMonogram(item, icon) {
    const text = monogram(shortLabel(item.title));
    icon.classList.add("icon--monogram");
    const mark = document.createElement("span");
    mark.className = "monogram";
    const length = Array.from(text).length;
    if (length === 2) mark.classList.add("monogram--pair");
    if (length > 2) mark.classList.add("monogram--long");
    mark.textContent = text;
    icon.appendChild(mark);
  }

  /* Relative luminance (WCAG) of an sRGB triple. */
  function luminance([red, green, blue]) {
    const channel = (value) => {
      const unit = value / 255;
      return unit <= 0.03928 ? unit / 12.92 : ((unit + 0.055) / 1.055) ** 2.4;
    };
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue);
  }

  /* Reads an icon's edge once it loads.
     - A shape drawn on a transparent square (a disc, say) takes its own edge colour as the tile fill, so it
       reads full-bleed instead of a shape boxed on a neutral plate.
     - A near-black or near-white edge is recorded in data-edge, so the theme can strengthen the tile's
       hairline where the tile would otherwise dissolve into the surface behind it. */
  function inspectIconEdges(image, icon) {
    try {
      const size = 24;
      const canvas = document.createElement("canvas");
      canvas.width = size;
      canvas.height = size;
      const context = canvas.getContext("2d", { willReadFrequently: true });
      context.drawImage(image, 0, 0, size, size);
      const { data } = context.getImageData(0, 0, size, size);
      const sample = (x, y) => {
        const offset = (y * size + x) * 4;
        return [data[offset], data[offset + 1], data[offset + 2], data[offset + 3]];
      };
      const last = size - 1;
      const middle = size / 2;
      const corners = [sample(0, 0), sample(last, 0), sample(0, last), sample(last, last)];
      const edges = [sample(middle, 2), sample(middle, last - 2), sample(2, middle), sample(last - 2, middle)];
      let edgeColour = null;
      if (corners.every((pixel) => pixel[3] <= 16)) {
        if (edges.some((pixel) => pixel[3] < 240)) return;
        const [red, green, blue] = edges[0];
        const uniform = edges.every((pixel) => Math.abs(pixel[0] - red) + Math.abs(pixel[1] - green) + Math.abs(pixel[2] - blue) < 24);
        if (!uniform) return;
        icon.style.backgroundColor = `rgb(${red}, ${green}, ${blue})`;
        edgeColour = [red, green, blue];
      } else {
        const rim = [sample(2, 2), sample(last - 2, 2), sample(2, last - 2), sample(last - 2, last - 2), ...edges];
        if (rim.some((pixel) => pixel[3] < 240)) return;
        edgeColour = [0, 1, 2].map((channel) => rim.reduce((sum, pixel) => sum + pixel[channel], 0) / rim.length);
      }
      const edgeLuminance = luminance(edgeColour);
      if (edgeLuminance < EDGE_DARK_LUMINANCE) icon.dataset.edge = "dark";
      else if (edgeLuminance > EDGE_LIGHT_LUMINANCE) icon.dataset.edge = "light";
    } catch {
      /* A tainted or undecodable image keeps the neutral plate and the standard hairline. */
    }
  }

  function buildIcon(item) {
    const icon = document.createElement("span");
    icon.className = "icon";
    if (item.icon_url) {
      const image = document.createElement("img");
      image.alt = "";
      image.decoding = "async";
      image.draggable = false;
      image.addEventListener("load", () => inspectIconEdges(image, icon), { once: true });
      image.addEventListener("error", () => {
        image.remove();
        buildMonogram(item, icon);
      });
      const iconUrl = new URL(item.icon_url, location.href);
      iconUrl.searchParams.set("fallback", "tile");
      image.src = iconUrl.href;
      icon.appendChild(image);
    } else {
      buildMonogram(item, icon);
    }
    return icon;
  }

  async function ensureToken() {
    if (state.token) return state.token;
    const response = await fetch("/api/config", { cache: "no-store" });
    if (!response.ok) throw new Error("Unable to initialize session token.");
    const data = await response.json();
    state.token = data.token;
    return state.token;
  }

  async function mutate(endpoint, payload, { keepalive = false } = {}) {
    const token = await ensureToken();
    const response = await fetch(endpoint, {
      method: "POST",
      keepalive,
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
    els.refreshButton.setAttribute("aria-busy", "true");
    els.refreshButton.setAttribute("aria-label", fresh ? "Refreshing" : "Refresh");
    try {
      const response = await fetch(fresh ? "/api/catalog?fresh=1" : "/api/catalog", { cache: "no-store" });
      if (!response.ok) throw new Error(`Applications are unavailable (${response.status}).`);
      state.catalog = await response.json();
      showError("");
      render();
    } catch (error) {
      showError(error.message || "Could not load applications.");
    } finally {
      els.refreshButton.disabled = false;
      els.refreshButton.removeAttribute("aria-busy");
      els.refreshButton.setAttribute("aria-label", "Refresh");
    }
  }

  function matchesQuery(item) {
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

  function buildTile(item, { inactive = false } = {}) {
    // A pinned application stays in the dock while offline, dimmed like the offline shelf.
    inactive = inactive || item.availability === "offline";
    const li = document.createElement("li");
    li.className = inactive ? "tile tile--inactive" : "tile";
    li.dataset.appId = item.id;

    const link = document.createElement("a");
    link.className = "tile-link";
    link.href = item.url;
    link.draggable = false;
    link.setAttribute("aria-label", inactive ? `${item.title}, ${item.archived ? "archived" : "offline"}` : item.title);
    link.title = item.title;

    const label = document.createElement("span");
    label.className = "tile-label";
    label.textContent = shortLabel(item.title);

    link.appendChild(buildIcon(item));
    link.appendChild(label);
    const badge = document.createElement("span");
    badge.className = "notification-count";
    badge.hidden = true;
    link.append(badge);
    updateBadge(badge, item.id);
    li.appendChild(link);

    const actions = document.createElement("button");
    actions.type = "button";
    actions.className = "tile-actions";
    actions.setAttribute("aria-haspopup", "menu");
    actions.setAttribute("aria-expanded", String(state.activeMenuId === item.id));
    actions.setAttribute("aria-label", `Actions for ${item.title}`);
    actions.appendChild(glyph("more"));
    li.appendChild(actions);
    return li;
  }

  function buildGrid(items, options) {
    const list = document.createElement("ul");
    list.className = "tile-grid";
    for (const item of items) list.appendChild(buildTile(item, options));
    return list;
  }

  /* Desktop columns share the dock's parity, so a centered dock sits on the grid's columns. */
  function gridColumnsFor(dockCount) {
    if (dockCount % 2 === 0) return 6;
    return dockCount >= 7 ? 7 : 5;
  }

  function render() {
    if (!state.catalog) return;
    closeActionMenu({ restoreFocus: false });

    const searching = Boolean(state.query.trim());
    const pinned = (state.catalog.pinned || []).filter(matchesQuery);
    const active = (state.catalog.active || []).filter(matchesQuery);
    const inactive = (state.catalog.inactive || []).filter(matchesQuery);

    state.items = new Map();
    for (const item of [...(state.catalog.pinned || []), ...(state.catalog.active || []), ...(state.catalog.inactive || [])]) {
      state.items.set(item.id, item);
    }
    els.launcher.style.setProperty("--grid-columns", String(gridColumnsFor((state.catalog.pinned || []).length)));

    const visibleCount = pinned.length + active.length;
    const resultCount = visibleCount + inactive.length;
    els.totalCount.textContent = searching
      ? `${resultCount} ${resultCount === 1 ? "result" : "results"}`
      : `${visibleCount} applications`;

    els.catalogRoot.textContent = "";
    const fragment = document.createDocumentFragment();

    if (searching) {
      // One result set while searching: pinned matches lead, and Enter opens the first.
      const results = [...pinned, ...active];
      if (results.length) {
        const section = document.createElement("section");
        section.className = "shelf shelf--results";
        section.setAttribute("aria-label", "Results");
        const grid = buildGrid(results);
        grid.firstElementChild.classList.add("tile--lead");
        section.appendChild(grid);
        fragment.appendChild(section);
      }
    } else {
      if (pinned.length) {
        const dock = document.createElement("section");
        dock.className = "dock";
        dock.setAttribute("aria-label", "Pinned");
        const list = buildGrid(pinned);
        list.className = "dock-list";
        dock.appendChild(list);
        fragment.appendChild(dock);
      }
      if (active.length) {
        const section = document.createElement("section");
        section.className = "shelf";
        section.setAttribute("aria-label", "All applications");
        section.appendChild(buildGrid(active));
        fragment.appendChild(section);
      }
    }

    if (inactive.length) {
      const details = document.createElement("details");
      details.className = "shelf-disclosure";
      if (searching || state.inactiveOpen) details.open = true;
      details.addEventListener("toggle", () => {
        if (!searching) state.inactiveOpen = details.open;
      });
      const summary = document.createElement("summary");
      summary.className = "shelf-summary";
      summary.appendChild(document.createTextNode("Offline and archived"));
      const count = document.createElement("span");
      count.className = "shelf-count";
      count.textContent = `· ${inactive.length}`;
      summary.appendChild(count);
      summary.appendChild(glyph("chevron", "shelf-chevron"));
      details.appendChild(summary);
      details.appendChild(buildGrid(inactive, { inactive: true }));
      fragment.appendChild(details);
    }

    if (!visibleCount && !inactive.length) {
      const empty = document.createElement("div");
      empty.className = "empty-state";
      const strong = document.createElement("strong");
      if (searching) {
        strong.textContent = "No matching applications";
        empty.appendChild(strong);
      } else {
        strong.textContent = "No applications yet";
        empty.appendChild(strong);
        const code = document.createElement("code");
        code.textContent = "personal-applications publish <id> <path>";
        empty.appendChild(code);
      }
      fragment.appendChild(empty);
    }

    els.catalogRoot.appendChild(fragment);
    updateDockClearance();
  }

  /* The phone dock floats over the page; keep the last row clear of it. */
  let observedDock;
  const dockObserver = "ResizeObserver" in window ? new ResizeObserver(() => updateDockClearance()) : null;
  function updateDockClearance() {
    const dock = els.catalogRoot.querySelector(".dock");
    if (observedDock !== dock) {
      dockObserver?.disconnect();
      if (dock) dockObserver?.observe(dock);
      observedDock = dock;
    }
    if (!dock || getComputedStyle(dock).position !== "fixed") {
      document.documentElement.style.removeProperty("--dock-clearance");
    } else {
      const clearance = Math.ceil(window.innerHeight - dock.getBoundingClientRect().top + 16);
      document.documentElement.style.setProperty("--dock-clearance", `${clearance}px`);
    }

  }
  window.addEventListener("resize", updateDockClearance);

  /* Action menu */
  function menuItems() {
    return [...els.actionMenu.querySelectorAll('[role="menuitem"]')];
  }

  function closeActionMenu({ restoreFocus = true } = {}) {
    if (els.popover.hidden && !state.activeMenuId) return;
    const anchor = state.menuAnchor;
    const hadFocus = els.popover.contains(document.activeElement);
    state.activeMenuId = null;
    state.menuAnchor = null;
    els.popover.hidden = true;
    els.scrim.hidden = true;
    els.lift.hidden = true;
    els.lift.textContent = "";
    els.actionMenu.textContent = "";
    els.popoverHeader.textContent = "";
    document.querySelectorAll('.tile-actions[aria-expanded="true"]').forEach((button) => {
      button.setAttribute("aria-expanded", "false");
    });
    if (restoreFocus && hadFocus && anchor && anchor.isConnected) anchor.focus({ preventScroll: true });
  }

  function addMenuItem(label, iconName, handler, { danger = false } = {}) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = danger ? "menu-item menu-item--danger" : "menu-item";
    button.setAttribute("role", "menuitem");
    button.tabIndex = -1;
    const text = document.createElement("span");
    text.textContent = label;
    button.appendChild(text);
    button.appendChild(glyph(iconName));
    button.addEventListener("click", async (event) => {
      event.stopPropagation();
      closeActionMenu({ restoreFocus: false });
      try {
        await handler();
      } catch (error) {
        showError(error.message);
      }
    });
    els.actionMenu.appendChild(button);
  }

  /* Time, address, and state live here rather than on the icon face. */
  function buildPopoverHeader(item) {
    const title = document.createElement("div");
    title.className = "popover-title";
    title.id = "popover-title";
    title.textContent = item.title;
    els.popoverHeader.appendChild(title);

    const status = item.archived ? "Archived" : item.availability === "offline" ? "Offline" : "";
    const opened = item.last_opened_at ? `Opened ${relativeTime(item.last_opened_at)}` : "";
    const parts = [status, opened, item.path_display || ""].filter(Boolean);
    if (parts.length) {
      const meta = document.createElement("div");
      meta.className = "popover-meta";
      meta.textContent = parts.join(" · ");
      els.popoverHeader.appendChild(meta);
    }
  }

  function positionPopover(rect, { atPointer = false } = {}) {
    const width = els.popover.offsetWidth;
    const height = els.popover.offsetHeight;
    const margin = 12;
    const gap = atPointer ? 2 : 10;
    const preferred = atPointer ? rect.left : rect.left + rect.width / 2 - width / 2;
    const left = Math.max(margin, Math.min(window.innerWidth - width - margin, preferred));
    const below = rect.bottom + gap;
    const fitsBelow = below + height + margin <= window.innerHeight;
    const top = fitsBelow ? below : Math.max(margin, rect.top - gap - height);
    const originX = Math.max(0, Math.min(width, rect.left + rect.width / 2 - left));
    els.popover.style.left = `${Math.round(left)}px`;
    els.popover.style.top = `${Math.round(top)}px`;
    els.popover.style.setProperty("--popover-origin", `${Math.round(originX)}px ${fitsBelow ? "top" : "bottom"}`);
  }

  /* Phone: lift a copy of the pressed icon above the blurred page, as the Home Screen does. */
  function liftIcon(icon) {
    const rect = icon.getBoundingClientRect();
    const copy = icon.cloneNode(true);
    els.lift.textContent = "";
    els.lift.appendChild(copy);
    els.lift.style.left = `${rect.left}px`;
    els.lift.style.top = `${rect.top}px`;
    els.lift.style.setProperty("--icon-size", `${rect.width}px`);
    els.lift.hidden = false;
    return rect;
  }

  function showInstallation(item) {
    const dialog = document.getElementById("installation");
    const link = document.getElementById("installation-link");
    const copy = document.getElementById("installation-copy");
    const address = document.getElementById("installation-address");
    const appleMobile = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
      (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    document.getElementById("installation-title").textContent = item.title;
    const steps = document.getElementById("installation-steps");
    if (appleMobile) {
      steps.textContent = "Open the app in Safari. Tap Share, then Add to Home Screen. Leave Open as Web App on and tap Add.";
    } else if (/Android/.test(navigator.userAgent)) {
      steps.textContent = "Open the app, tap ⋮, then choose Install and create shortcut or Add to Home screen. Tap Install.";
    } else {
      steps.textContent = "Open the app in your browser, then choose Install from the address bar or browser menu.";
    }
    document.getElementById("installation-close").onclick = () => dialog.close();
    link.href = item.direct_url || item.url;
    address.value = link.href;
    address.hidden = true;
    copy.textContent = "Copy link";
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(link.href);
        copy.textContent = "Copied";
      } catch {
        address.hidden = false;
        address.select();
      }
    };
    dialog.showModal();
  }

  function openActionMenu(item, anchor, { toggle = true, point = null, touch = false } = {}) {
    if (state.activeMenuId === item.id) {
      if (toggle) closeActionMenu();
      return;
    }
    closeActionMenu({ restoreFocus: false });
    state.activeMenuId = item.id;
    state.menuAnchor = anchor;
    const tile = anchor.closest(".tile");
    tile?.querySelector(".tile-actions")?.setAttribute("aria-expanded", "true");

    buildPopoverHeader(item);
    const inactive = item.archived || item.availability === "offline";

    if (!inactive) {
      addMenuItem("Add to Home Screen…", "install", () => showInstallation(item));
      addMenuItem(item.pinned ? "Unpin" : "Pin", item.pinned ? "unpin" : "pin", async () => {
        await mutate("/api/pin", { id: item.id, pinned: !item.pinned });
        showToast(item.pinned ? "Unpinned" : "Pinned");
        await loadCatalog();
      });
    }

    if (item.direct_url) {
      addMenuItem("Open direct", "direct", async () => {
        window.open(item.direct_url, "_blank", "noopener");
      });
    }

    const muted = !!state.notifications?.settings[item.id]?.muted;
    addMenuItem(muted ? "Unmute notifications" : "Mute notifications", "bell", async () => {
      await PersonalAppNotifications.setSettings({muted:!muted}, item.id);
      await refreshNotifications();
    });

    addMenuItem("Rename…", "rename", async () => {
      openRenameDialog(item);
    });

    addMenuItem("Copy link", "link", async () => {
      const absolute = new URL(item.direct_url || item.url, window.location.origin).href;
      try {
        await navigator.clipboard.writeText(absolute);
        showToast("Link copied");
      } catch {
        showToast(absolute);
      }
    });

    addMenuItem("Send feedback…", "link", async () => {
      const url = new URL("/feedback", location.origin);
      url.searchParams.set("application", item.id);
      url.searchParams.set("title", item.title);
      const page = new URL(item.direct_url || item.url, location.origin);
      url.searchParams.set("page", page.origin + page.pathname);
      window.open(url.href, "_blank", "noopener");
    });

    const divider = document.createElement("div");
    divider.className = "menu-divider";
    divider.setAttribute("role", "separator");
    els.actionMenu.appendChild(divider);

    addMenuItem(
      item.archived ? "Restore" : "Archive",
      item.archived ? "restore" : "archive",
      async () => {
        await mutate("/api/archive", { id: item.id, archived: !item.archived });
        showToast(item.archived ? "Restored" : "Archived");
        await loadCatalog();
      },
      { danger: !item.archived }
    );

    els.scrim.hidden = false;
    els.popover.hidden = false;
    const icon = tile?.querySelector(".icon");
    if (point) {
      positionPopover({ left: point.x, right: point.x, top: point.y, bottom: point.y, width: 0, height: 0 }, { atPointer: true });
    } else if (PHONE.matches && icon) {
      positionPopover(liftIcon(icon));
    } else {
      positionPopover((tile?.querySelector(".tile-link") || anchor).getBoundingClientRect());
    }
    // Keyboard and pointer opens put focus on the first item; a touch open focuses the menu itself,
    // so no row looks pre-selected under the finger.
    const first = menuItems()[0];
    if (touch) els.actionMenu.focus({ preventScroll: true });
    else if (first) first.focus({ preventScroll: true });
  }

  els.actionMenu.addEventListener("keydown", (event) => {
    const items = menuItems();
    const index = items.indexOf(document.activeElement);
    let next = null;
    if (index === -1 && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      (event.key === "ArrowDown" ? items[0] : items[items.length - 1])?.focus();
      return;
    }
    if (event.key === "ArrowDown") next = items[(index + 1) % items.length];
    else if (event.key === "ArrowUp") next = items[(index - 1 + items.length) % items.length];
    else if (event.key === "Home") next = items[0];
    else if (event.key === "End") next = items[items.length - 1];
    else if (event.key === "Tab") {
      closeActionMenu();
      return;
    }
    if (next) {
      event.preventDefault();
      next.focus();
    }
  });

  /* Opening paths: the actions button (hover or keyboard focus), right-click, and long-press. */
  function itemFor(element) {
    const id = element?.closest(".tile")?.dataset.appId;
    return id ? state.items.get(id) : null;
  }

  els.catalogRoot.addEventListener("click", (event) => {
    const badge = event.target.closest(".tile-actions");
    if (badge) {
      event.preventDefault();
      event.stopPropagation();
      const item = itemFor(badge);
      if (item) openActionMenu(item, badge);
      return;
    }
    const link = event.target.closest(".tile-link");
    if (!link) return;
    const item = itemFor(link);
    if (item && !item.url.startsWith("/open/")) {
      mutate("/api/open", { id: item.id }, { keepalive: true }).catch(() => {});
    }
  });

  // A release can be retargeted to the overlay, including a menu item under the finger.
  // Ignore it in capture, but never discard the next deliberate tap or keyboard action.
  document.addEventListener("pointerdown", () => {
    state.suppressClick = false;
    cancelPress();
  }, true);
  document.addEventListener("click", (event) => {
    if (!state.suppressClick || event.detail === 0) return;
    state.suppressClick = false;
    event.preventDefault();
    event.stopPropagation();
  }, true);

  els.catalogRoot.addEventListener("contextmenu", (event) => {
    const link = event.target.closest(".tile-link");
    if (!link) return;
    const item = itemFor(link);
    if (!item) return;
    event.preventDefault();
    if (state.suppressClick) return;
    cancelPress();
    const touch = state.lastPointer !== "mouse" && event.button !== 2;
    const atPointer = state.lastPointer === "mouse" && event.button === 2;
    state.suppressClick = touch;
    openActionMenu(item, link, {
      toggle: false,
      point: atPointer ? { x: event.clientX, y: event.clientY } : null,
      touch,
    });
  });

  function cancelPress() {
    if (state.press) clearTimeout(state.press.timer);
    state.press = null;
  }

  els.catalogRoot.addEventListener("pointerdown", (event) => {
    state.lastPointer = event.pointerType || "mouse";
    if (state.lastPointer === "mouse" || !event.isPrimary) return;
    const link = event.target.closest(".tile-link");
    if (!link) return;
    const press = { id: event.pointerId, x: event.clientX, y: event.clientY };
    press.timer = setTimeout(() => {
      cancelPress();
      const item = itemFor(link);
      if (!link.isConnected || !item) return;
      state.suppressClick = true;
      openActionMenu(item, link, { toggle: false, touch: true });
      navigator.vibrate?.(8);
    }, LONG_PRESS_MS);
    state.press = press;
  });

  document.addEventListener("pointermove", (event) => {
    if (state.press?.id !== event.pointerId) return;
    if (Math.hypot(event.clientX - state.press.x, event.clientY - state.press.y) > LONG_PRESS_SLOP) cancelPress();
  }, true);

  for (const type of ["pointerup", "pointercancel"]) {
    document.addEventListener(type, cancelPress, true);
  }
  document.addEventListener("touchend", (event) => {
    if (state.suppressClick && event.cancelable) event.preventDefault();
  }, { capture: true, passive: false });
  window.addEventListener("blur", cancelPress);

  /* Rename */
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

  /* Wiring */
  els.refreshButton.addEventListener("click", () => loadCatalog({ fresh: true }));
  els.retryButton.addEventListener("click", () => loadCatalog({ fresh: true }));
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
    } else if (event.key === "Enter" && state.query.trim()) {
      const lead = els.catalogRoot.querySelector(".tile--lead .tile-link");
      if (lead) {
        event.preventDefault();
        lead.click();
      }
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
      showToast("Renamed");
      await loadCatalog();
    } catch (error) {
      showError(error.message);
    }
  });

  els.scrim.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    if (!state.suppressClick) closeActionMenu({ restoreFocus: false });
  });

  document.addEventListener("click", (event) => {
    if (!els.popover.hidden && !els.popover.contains(event.target)) closeActionMenu({ restoreFocus: false });
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (!els.popover.hidden) closeActionMenu();
      else if (!els.renameDialog.hidden) closeRenameDialog();
      return;
    }
    // Type anywhere to search, as in Launchpad; "/" also focuses the field.
    const target = event.target;
    const typing = target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement || target?.isContentEditable;
    if (drawer.open || typing || event.metaKey || event.ctrlKey || event.altKey) return;
    if (!els.popover.hidden || !els.renameDialog.hidden) return;
    if (event.key === "/") {
      event.preventDefault();
      els.searchInput.focus();
    } else if (event.key.length === 1 && event.key.trim()) {
      els.searchInput.focus();
    }
  });

  window.addEventListener("scroll", () => {
    cancelPress();
    closeActionMenu({ restoreFocus: false });
  }, { passive: true });

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/service-worker.js").catch(() => {});
  }

  const drawer = document.getElementById("notification-drawer");
  const bell = document.getElementById("notification-bell");
  const history = document.getElementById("notification-history");
  const read = document.getElementById("notifications-read");
  function updateBadge(badge, id) {
    const count = state.notifications?.unread_by_application[id] || 0;
    badge.hidden = !count;
    badge.textContent = String(count);
    badge.setAttribute("aria-label", count + " unread");
  }
  async function refreshNotifications() {
    try {
      const status = await PersonalAppNotifications.getStatus();
      state.notifications = status;
      await PersonalAppNotifications.badge(status);
      bell.setAttribute("aria-label", status.unread_total ? "Notifications, " + status.unread_total + " unread" : "Notifications");
      bell.toggleAttribute("data-unread", !!status.unread_total);
      els.catalogRoot.querySelectorAll(".tile").forEach(tile => updateBadge(tile.querySelector(".notification-count"), tile.dataset.appId));
      read.disabled = !status.unread_total;
      history.replaceChildren();
      for (const item of status.items) {
        const li = document.createElement("li");
        const link = document.createElement("a");
        link.href = item.url;
        link.textContent = item.title;
        link.addEventListener("click", async event => {
          if (event.metaKey || event.ctrlKey) return;
          event.preventDefault();
          try { await PersonalAppNotifications.markRead([item.id]); } finally { location.assign(link.href); }
        });
        const body = document.createElement("p");
        body.textContent = item.body;
        li.append(link, body);
        history.append(li);
      }
      if (!status.items.length) history.textContent = "No notifications yet.";
    } catch (error) {
      history.textContent = "Notification history unavailable.";
    }
  }
  bell.addEventListener("click", () => {
    drawer.showModal();
    PersonalAppNotifications.mountControl(document.getElementById("notification-controls"));
    refreshNotifications();
  });
  read.addEventListener("click", async () => {
    try { await PersonalAppNotifications.markRead(); await refreshNotifications(); }
    catch (error) { showToast(error.message); }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshNotifications(); });
  navigator.serviceWorker?.addEventListener("message", event => {
    if (event.data?.type === "notification-change") refreshNotifications();
  });
  loadCatalog();
  refreshNotifications();
})();
