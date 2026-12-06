/* One quiet feedback link for hosted, proxied and standalone personal apps. */
(() => {
  "use strict";
  if (window.PersonalAppFeedback) return;
  const script = document.currentScript;
  const hub = new URL(script.src).origin;
  const application = script.dataset.application;
  if (!application) return;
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
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount, {once: true});
  else mount();
})();
