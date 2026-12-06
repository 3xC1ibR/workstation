(() => {
  "use strict";
  const params = new URLSearchParams(location.search);
  const application = params.get("application") || "personal-applications";
  const key = "personal-app-feedback:" + application;
  const form = document.getElementById("feedback-form");
  const kind = document.getElementById("feedback-kind");
  const message = document.getElementById("feedback-message");
  const status = document.getElementById("feedback-status");
  const submit = document.getElementById("feedback-submit");
  let identifier = crypto.randomUUID();
  let pending = null;
  let sending = false;
  let context = {page_url: params.get("page") || "", page_title: (params.get("title") || "").slice(0, 300),
    user_agent: navigator.userAgent, viewport: params.get("viewport") || `${innerWidth}×${innerHeight}`};
  const applicationNames = {launcher: "Applications", "personal-applications": "Applications", ramble: "Ramble", "touch-puck": "TouchPuck"};
  document.getElementById("feedback-application").textContent = params.get("title") || applicationNames[application] ||
    application.replace(/^tailnet:/, "").split("-").map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(" ");
  function saveDraft() {
    try { localStorage.setItem(key, JSON.stringify({id: identifier, kind: kind.value, message: message.value, context, pending})); } catch {}
  }
  try {
    const draft = JSON.parse(localStorage.getItem(key));
    if (draft && typeof draft.message === "string") {
      identifier = draft.id || identifier;
      kind.value = draft.kind === "feature" ? "feature" : "bug";
      message.value = draft.message;
      if (draft.context) context = draft.context;
      if (draft.pending && draft.pending.id === identifier) pending = draft.pending;
    }
  } catch {}
  form.addEventListener("input", () => { pending = null; identifier = crypto.randomUUID(); saveDraft(); });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (sending) return;
    if (!message.value.trim()) { message.focus(); return; }
    submit.disabled = true;
    kind.disabled = true;
    message.disabled = true;
    sending = true;
    submit.textContent = "Saving…";
    status.textContent = "";
    pending ||= {id: identifier, application, kind: kind.value, message: message.value.trim(), ...context};
    saveDraft();
    try {
      const response = await fetch("/api/feedback", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(pending), signal: AbortSignal.timeout(15000)});
      const result = await response.json();
      if (!response.ok || !result.id || !result.saved_at) throw new Error(result.error || "Save failed.");
      try { localStorage.removeItem(key); } catch {}
      form.hidden = true;
      const success = document.getElementById("feedback-success");
      success.hidden = false;
      document.getElementById("feedback-reference").textContent = "Reference: " + result.id;
      success.focus();
    } catch {
      status.textContent = "Your report could not be saved. Your draft is still here. Try saving again.";
    } finally {
      sending = false;
      kind.disabled = false;
      message.disabled = false;
      submit.disabled = false;
      submit.textContent = "Save feedback";
    }
  });
  // Retry only reports the user submitted; unsubmitted drafts remain drafts.
  function retryPending() { if (pending && !sending && !form.hidden) form.requestSubmit(); }
  window.addEventListener("online", retryPending);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) retryPending(); });
  document.getElementById("feedback-another").addEventListener("click", () => {
    identifier = crypto.randomUUID(); pending = null; message.value = "";
    document.getElementById("feedback-success").hidden = true; form.hidden = false; message.focus();
  });
  if (pending && navigator.onLine) queueMicrotask(retryPending);
})();
