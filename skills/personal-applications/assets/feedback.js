/* One quiet feedback link for hosted, proxied and standalone personal apps. */
(() => {
  "use strict";
  if (window.PersonalAppFeedback) return;
  const script = document.currentScript;
  const hub = new URL(script.src).origin;
  const application = script.dataset.application;
  if (!application) return;
  // Standalone services already include this common SDK. Never opt in a
  // temporary page or a display appliance by inferring from its user agent.
  const standalone = ["status", "film-recommender", "mandarin-acquisition", "morning-edition",
    "research-reader", "cockpit", "bedside-printer"];
  let sheet = document.querySelector('link[href*="/sdk/display.css"]');
  // The first navigation after an upgrade can still have the old cached HTML.
  const cachedLauncher = application === "personal-applications" && ["/", "/open/", "/operations"].includes(location.pathname);
  const cachedEdition = application === "morning-edition-companion" && location.pathname.startsWith("/applications/morning-edition-companion/");
  if (!sheet && ((standalone.includes(application) && location.origin !== hub) || cachedLauncher || cachedEdition)) {
    sheet = document.createElement("link");
    sheet.rel = "stylesheet";
    sheet.href = hub + "/sdk/display.css?application=" + encodeURIComponent(application);
    document.head.append(sheet);
  }
  if (sheet) {
    const isReader = () => getComputedStyle(document.documentElement).getPropertyValue("--display-profile").trim() === "eink";
    const originalColors = new Map();
    function adjustChrome() {
      const paper = getComputedStyle(document.documentElement).getPropertyValue("--reader-paper").trim();
      if (paper) {
        for (const meta of document.querySelectorAll('meta[name="theme-color"]')) {
          if (!originalColors.has(meta)) originalColors.set(meta, meta.content);
          meta.content = paper;
        }
      } else {
        for (const [meta, color] of originalColors) meta.content = color;
        originalColors.clear();
      }
    }
    window.addEventListener("pageshow", event => {
      if (event.persisted && navigator.onLine) sheet.href = sheet.href;
    });
    sheet.addEventListener("load", adjustChrome);
    adjustChrome();
    // Only page reading surfaces. Leave forms, audio controls and the OS
    // volume keys alone. Some BOOX configurations send PageUp/PageDown.
    if (["personal-feed", "morning-edition-companion"].includes(application)) {
      document.addEventListener("keydown", event => {
        if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
            !["PageUp", "PageDown"].includes(event.key) || !isReader() ||
            event.target.closest?.("input, textarea, select, [contenteditable], dialog, video, audio")) return;
        const article = document.querySelector(".reader.open");
        const target = article || document.scrollingElement;
        const bar = document.querySelector(article ? ".reader-bar" : ".bar, .section-jump");
        const overlap = (bar?.offsetHeight || 0) + 48;
        event.preventDefault();
        target.scrollBy({top: Math.max(1, target.clientHeight - overlap) *
          (event.key === "PageDown" ? 1 : -1), behavior: "instant"});
      });
    }
  }
  function feedbackURL(overrides = {}) {
    const url = new URL("/feedback", hub);
    url.searchParams.set("application", overrides.application || application);
    url.searchParams.set("title", overrides.title || document.title);
    // Queries/fragments may contain authentication or private application state.
    url.searchParams.set("page", overrides.page || location.origin + location.pathname);
    url.searchParams.set("viewport", `${innerWidth}×${innerHeight}`);
    return url.href;
  }
  window.PersonalAppFeedback = {url: feedbackURL, open: (options) => window.open(feedbackURL(options), "_blank", "noopener")};
  document.addEventListener("keydown", (event) => {
    if ((event.metaKey || event.ctrlKey) && event.shiftKey && event.code === "Period") {
      event.preventDefault(); window.PersonalAppFeedback.open();
    }
  });
  function mount() {
    if (document.querySelector("personal-app-feedback") || script.dataset.control === "none") return;
    if (window.parent !== window) {
      try { if (window.parent.document.querySelector("personal-app-feedback")) return; } catch {}
    }
    const control = document.createElement("personal-app-feedback");
    if (script.dataset.clearance) control.style.setProperty("--feedback-clearance", script.dataset.clearance);
    const shadow = control.attachShadow({mode: "open"});
    const tokens = document.createElement("link");
    tokens.rel = "stylesheet";
    tokens.href = hub + "/tokens.css";
    const style = document.createElement("link");
    style.rel = "stylesheet";
    style.href = hub + "/sdk/feedback.css";
    const link = document.createElement("a");
    link.className = "feedback-launcher";
    link.textContent = "Feedback";
    link.href = feedbackURL();
    link.target = "_blank";
    link.rel = "noopener";
    link.setAttribute("aria-label", "Report a bug or request a feature");
    link.title = "Report a bug or request a feature";
    link.addEventListener("click", (event) => { event.stopPropagation(); link.href = feedbackURL(); });
    for (const type of ["pointerdown", "pointerup", "touchstart", "touchend"]) {
      link.addEventListener(type, event => event.stopPropagation(), {passive: true});
    }
    shadow.append(tokens, style, link);
    document.body.append(control);
    observeObstacles(control, link, style);
  }
  /* The control sits in the bottom-right corner and rises only above a bar that occupies that corner:
     a fixed layer or a bottom-sticky element. Taller layers are sheets or overlays, not bars. */
  const BAR_HEIGHT_LIMIT = 0.5;
  function anchoredLayer(element) {
    for (let node = element; node && node !== document.body && node !== document.documentElement;
         node = node.parentElement || node.getRootNode().host) {
      const style = getComputedStyle(node);
      if (style.position === "fixed" || style.position === "sticky" && style.bottom !== "auto") {
        return style.opacity === "0" ? null : node;
      }
    }
    return null;
  }
  function obstacleOffset(control, corner, bottom, visibleHeight) {
    let top = Infinity;
    const checked = new Set();
    for (const x of [corner.left + 1, (corner.left + corner.right) / 2, corner.right - 1]) {
      for (const y of [corner.top + 1, (corner.top + corner.bottom) / 2, corner.bottom - 1]) {
        for (const element of document.elementsFromPoint(x, y)) {
          if (element === control || checked.has(element)) continue;
          checked.add(element);
          const layer = anchoredLayer(element);
          if (!layer) continue;
          const box = layer.getBoundingClientRect();
          if (box.height <= visibleHeight * BAR_HEIGHT_LIMIT) top = Math.min(top, box.top);
        }
      }
    }
    return Math.max(0, Math.ceil(bottom - top));
  }
  function observeObstacles(control, link, stylesheet) {
    let frame = 0;
    const place = () => {
      frame = 0;
      link.style.removeProperty("--feedback-viewport-offset");
      link.style.removeProperty("--feedback-obstacle-offset");
      const style = getComputedStyle(link);
      if (style.position !== "fixed") return;
      let corner = link.getBoundingClientRect();
      if (!corner.width || !corner.height) return;
      // Use the edge that fixed positioning actually resolves against. Safari may
      // have accounted for the toolbar already. Leave pinch-zoom panning native.
      const bottom = corner.bottom + parseFloat(style.bottom);
      const viewport = window.visualViewport;
      const visibleHeight = viewport?.scale === 1 ? viewport.height : innerHeight;
      if (viewport?.scale === 1) {
        const visibleBottom = viewport.offsetTop + visibleHeight;
        // WebKit can report a stale fixed rectangle while the toolbar animates.
        const offset = Math.max(0, Math.min(bottom, innerHeight) - visibleBottom);
        if (offset > 1) {
          link.style.setProperty("--feedback-viewport-offset", `${offset}px`);
          corner = link.getBoundingClientRect();
        }
      }
      const obstacle = obstacleOffset(control, corner, Math.min(bottom, innerHeight), visibleHeight);
      if (obstacle) link.style.setProperty("--feedback-obstacle-offset", `${obstacle}px`);
    };
    const schedule = () => { if (!frame) frame = requestAnimationFrame(place); };
    new MutationObserver(schedule).observe(document.body, {
      childList: true, subtree: true, attributes: true, attributeFilter: ["class", "style", "hidden", "open"],
    });
    for (const type of ["resize", "scroll", "transitionend", "animationend"]) {
      addEventListener(type, schedule, {passive: true, capture: true});
    }
    window.visualViewport?.addEventListener("resize", schedule);
    window.visualViewport?.addEventListener("scroll", schedule, {passive: true});
    stylesheet.addEventListener("load", schedule);
    schedule();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount, {once: true});
  else mount();
})();
