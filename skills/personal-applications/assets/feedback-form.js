function feedbackSource(value) {
  try {
    const url = new URL(value);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password ||
        ![location.hostname, "localhost", "127.0.0.1", "[::1]"].includes(url.hostname) ||
        url.pathname === "/feedback") return null;
    return url;
  } catch { return null; }
}

// Retain a retry only while a submitted report is awaiting acknowledgement.
const feedbackRetries = new Map();
function retryFeedback() {
  for (const retry of feedbackRetries.values()) retry();
}
window.addEventListener("online", retryFeedback);
document.addEventListener("visibilitychange", () => { if (!document.hidden) retryFeedback(); });

function configureFeedbackForm(root, destination) {
  const params = destination.searchParams;
  const application = params.get("application") || "personal-applications";
  const key = "personal-app-feedback:" + application;
  const form = root.querySelector("#feedback-form");
  const kind = root.querySelector("#feedback-kind");
  const message = root.querySelector("#feedback-message");
  const status = root.querySelector("#feedback-status");
  const submit = root.querySelector("#feedback-submit");
  const success = root.querySelector("#feedback-success");
  const heading = root.querySelector("#feedback-heading");
  const originalHeading = heading.textContent;
  const directory = ["personal-applications", "launcher", "app-hub"].includes(application);
  const name = directory ? "Applications" : application === "touch-puck" ? "TouchPuck" :
    application.replace(/^tailnet:/, "").split("-").map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(" ");
  root.querySelector("#feedback-application").textContent = params.get("title") || name;
  let source = feedbackSource(params.get("page"));
  if (root === document) {
    source ||= feedbackSource(document.referrer);
    const fallback = !directory && /^[a-z0-9][a-z0-9:-]{0,100}$/.test(application)
      ? "/open/" + encodeURIComponent(application) : "/";
    const address = source?.href || fallback;
    const label = address === "/" || address === location.origin + "/" ? "Applications" :
      "Back to " + (directory ? "previous page" : name);
    for (const link of root.querySelectorAll(".feedback-back, .feedback-return")) {
      link.href = address;
      link.textContent = (link.classList.contains("feedback-back") ? "← " : "") + label;
    }
  }
  const initialContext = {
    page_url: source ? source.origin + source.pathname : "",
    page_title: (params.get("title") || "").slice(0, 300),
    user_agent: navigator.userAgent, viewport: params.get("viewport") || `${innerWidth}×${innerHeight}`
  };
  let context = initialContext;
  let identifier = crypto.randomUUID();
  let pending = null;
  let sending = false;
  function readDraft() {
    try { return JSON.parse(localStorage.getItem(key)); } catch { return null; }
  }
  function saveDraft() {
    try { localStorage.setItem(key, JSON.stringify({id: identifier, kind: kind.value, message: message.value, context, pending})); } catch {}
  }
  const draft = readDraft();
  if (typeof draft?.message === "string") {
    identifier = draft.id || identifier;
    kind.value = draft.kind === "feature" ? "feature" : "bug";
    message.value = draft.message;
    if (draft.context) context = draft.context;
    if (draft.pending?.id === identifier) pending = draft.pending;
  }
  form.addEventListener("input", () => {
    pending = null;
    feedbackRetries.delete(key);
    status.textContent = "";
    identifier = crypto.randomUUID();
    saveDraft();
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    sendFeedback();
  });
  async function sendFeedback() {
    if (sending) return;
    if (!message.value.trim()) { message.focus(); return; }
    submit.disabled = kind.disabled = message.disabled = sending = true;
    submit.textContent = "Saving…";
    status.textContent = "";
    pending ||= {id: identifier, application, kind: kind.value, message: message.value.trim(), ...context};
    saveDraft();
    feedbackRetries.set(key, retryPending);
    let response;
    try {
      response = await fetch(new URL("/api/feedback", destination), {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(pending), signal: AbortSignal.timeout(15000)
      });
      const result = await response.json();
      if (!response.ok || result.id !== identifier || !result.saved_at) throw new Error("Save failed.");
      if (readDraft()?.id === identifier) {
        try { localStorage.removeItem(key); } catch {}
      }
      pending = null;
      if (feedbackRetries.get(key) === retryPending) feedbackRetries.delete(key);
      heading.textContent = "Feedback saved";
      form.hidden = true;
      success.hidden = false;
      root.querySelector("#feedback-reference").textContent = "Reference: " + result.id;
      if (root === document || root.open) success.focus();
    } catch {
      status.textContent = "We couldn’t save your feedback. Your draft is here. Try again.";
      try {
        localStorage.setItem("personal-app-feedback:last-failure", JSON.stringify({
          time: new Date().toISOString(), application, operation: "POST /api/feedback",
          status: response?.status || "Network error"
        }));
      } catch {}
    } finally {
      submit.disabled = kind.disabled = message.disabled = sending = false;
      submit.textContent = "Save feedback";
    }
  }
  root.querySelector("#feedback-another").addEventListener("click", () => {
    identifier = crypto.randomUUID();
    context = initialContext;
    heading.textContent = originalHeading;
    message.value = "";
    success.hidden = true;
    form.hidden = false;
    message.focus();
  });
  // Only retry a submitted report. A replacement draft may belong to another tab.
  function retryPending() {
    if (sending) return;
    if (readDraft()?.pending?.id === identifier) sendFeedback();
    else if (feedbackRetries.get(key) === retryPending) feedbackRetries.delete(key);
  }
  if (pending) {
    feedbackRetries.set(key, retryPending);
    if (navigator.onLine) queueMicrotask(retryPending);
  }
}

if (document.currentScript.hasAttribute("data-feedback-page")) {
  configureFeedbackForm(document, new URL(location.href));
}
