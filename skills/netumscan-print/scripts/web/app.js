// Bedside Printer: render a note in the browser into the exact 1-bit, 576-dot image the printer
// prints, then send it to this print server. The server re-prepares the PNG and enforces policy.
"use strict";

const DOTS = 576;                 // printable width in printer dots (72 mm at 8 dots/mm)
const MARGIN = 20;                // dots on each side
const TOP = 14;                   // dots above the first line
const BOTTOM = 22;                // dots below the last line
const DEFAULT_MAXIMUM_ROWS = 4096; // helper default; longer jobs pass maximum_length_mm
const JOB_LIMIT_MM = 5000;        // server default per-job limit for this kind of sender
const FEED_ALLOWANCE_MM = 12;     // the server adds this to every job's paper cost
const CANVAS_AREA_LIMIT = 16e6;   // stay below iOS Safari's canvas area ceiling
const SIZES = { S: 24, M: 32, L: 44, XL: 64 }; // font size in dots; 24 dots is about 8.5 pt
const FACES = {
  plain: { stack: 'system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif', weight: 500 },
  cute: { stack: '"Chalkboard SE", "Comic Sans MS", "Marker Felt", cursive', weight: 400 },
  typewriter: { stack: '"American Typewriter", "Courier New", Courier, monospace', weight: 400 },
};
const FINAL_STATES = new Set(["usb_transfer_complete", "transfer_uncertain", "not_submitted", "refused", "rejected", "validated"]);
const DRAFT_KEY = "bedside-printer.draft.v1";
const RECENT_KEY = "bedside-printer.recent.v1";
const RECENT_LIMIT = 15;
const STATUS_INTERVAL_MS = 30000;
const DRY_RUN = new URLSearchParams(location.search).get("dry_run") === "1";

const element = (id) => document.getElementById(id);
const note = element("note");
const controls = element("controls");
const preview = element("preview");
const printButton = element("print");
const line = element("line");
const recentSection = element("recent");
const recentList = element("recent-list");
const measurer = document.createElement("canvas").getContext("2d");

let printer = { phase: "checking" };
let sending = false;
let rendered = null;
let notice = null; // the last print's outcome; it stays until the note changes

// Storage --------------------------------------------------------------------------------------

function readStored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}

function writeStored(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private mode: keep working */ }
}

function settings() {
  return { face: controls.face.value, size: controls.size.value, align: controls.align.value };
}

function applySettings(saved) {
  for (const name of ["face", "size", "align"]) {
    const input = saved && controls.querySelector(`input[name="${name}"][value="${saved[name]}"]`);
    if (input) input.checked = true;
  }
}

// Layout and rendering -------------------------------------------------------------------------

function graphemes(text) {
  if (typeof Intl.Segmenter === "function") {
    return Array.from(new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(text), (part) => part.segment);
  }
  return Array.from(text);
}

function wrapParagraph(context, paragraph, width) {
  const lines = [];
  let line = "";
  for (const token of paragraph.split(/(\s+)/).filter(Boolean)) {
    if (/^\s+$/.test(token)) {
      if (line || lines.length === 0) line += token; // keep indentation, drop spaces at a wrap
      continue;
    }
    if (context.measureText(line + token).width <= width) { line += token; continue; }
    if (line.trim()) { lines.push(line.trimEnd()); line = ""; }
    if (context.measureText(token).width <= width) { line = token; continue; }
    for (const piece of graphemes(token)) { // a word wider than the paper breaks anywhere
      if (line && context.measureText(line + piece).width > width) { lines.push(line); line = piece; } else { line += piece; }
    }
  }
  lines.push(line.trimEnd());
  return lines;
}

function layoutLines(context, text, width) {
  const paragraphs = text.replace(/\r\n?/g, "\n").replace(/\t/g, "    ").split("\n");
  const lines = paragraphs.flatMap((paragraph) => (paragraph.trim() ? wrapParagraph(context, paragraph, width) : [""]));
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  while (lines.length && !lines[0].trim()) lines.shift();
  return lines;
}

// Text is thresholded; coloured pixels (emoji) are Atkinson-dithered so they keep their shading.
function quantize(context, width, height) {
  const image = context.getImageData(0, 0, width, height);
  const data = image.data;
  const luminance = new Float32Array(width * height);
  const coloured = new Uint8Array(width * height);
  for (let index = 0, offset = 0; index < luminance.length; index += 1, offset += 4) {
    const red = data[offset], green = data[offset + 1], blue = data[offset + 2];
    const value = 0.299 * red + 0.587 * green + 0.114 * blue;
    coloured[index] = Math.max(red, green, blue) - Math.min(red, green, blue) > 64 ? 1 : 0;
    luminance[index] = coloured[index] ? 255 * Math.pow(value / 255, 1.8) : value; // darken pale emoji colours
  }
  const spread = [[1, 0], [2, 0], [-1, 1], [0, 1], [1, 1], [0, 2]];
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const index = y * width + x;
      const old = luminance[index];
      const value = old < (coloured[index] ? 128 : 150) ? 0 : 255;
      if (coloured[index]) {
        const error = (old - value) / 8;
        for (const [dx, dy] of spread) {
          const nx = x + dx, ny = y + dy;
          if (nx >= 0 && nx < width && ny < height && coloured[ny * width + nx]) luminance[ny * width + nx] += error;
        }
      }
      const offset = index * 4;
      data[offset] = data[offset + 1] = data[offset + 2] = value;
      data[offset + 3] = 255;
    }
  }
  context.putImageData(image, 0, 0);
}

function renderNote(text, options, target) {
  const face = FACES[options.face] || FACES.plain;
  const size = SIZES[options.size] || SIZES.M;
  const lineHeight = Math.round(size * 1.32);
  const font = (scale) => `${face.weight} ${size * scale}px ${face.stack}`;
  measurer.font = font(2);
  const lines = layoutLines(measurer, text, (DOTS - 2 * MARGIN) * 2);
  const rows = TOP + lines.length * lineHeight + BOTTOM;
  const scale = DOTS * 2 * rows * 2 > CANVAS_AREA_LIMIT ? 1 : 2; // draw at 2x, then reduce, for clean edges

  const large = document.createElement("canvas");
  large.width = DOTS * scale;
  large.height = rows * scale;
  const drawing = large.getContext("2d");
  drawing.fillStyle = "#fff";
  drawing.fillRect(0, 0, large.width, large.height);
  drawing.fillStyle = "#000";
  drawing.font = font(scale);
  drawing.textBaseline = "alphabetic";
  const centred = options.align === "center";
  drawing.textAlign = centred ? "center" : "left";
  const x = centred ? large.width / 2 : MARGIN * scale;
  lines.forEach((line, index) => {
    drawing.fillText(centred ? line.trim() : line, x, (TOP + index * lineHeight + size) * scale);
  });

  target.width = DOTS;
  target.height = rows;
  const output = target.getContext("2d", { willReadFrequently: true });
  output.imageSmoothingEnabled = true;
  output.imageSmoothingQuality = "high";
  output.fillStyle = "#fff";
  output.fillRect(0, 0, DOTS, rows);
  output.drawImage(large, 0, 0, DOTS, rows);
  large.width = large.height = 1; // Release the supersampled backing store before dithering.
  quantize(output, DOTS, rows);
  return { rows, mm: rows / 8 };
}

function describeLength(mm) {
  return mm >= 1000 ? `${(mm / 1000).toFixed(2)} m` : `${Math.round(mm)} mm`;
}

function fitNote() { // grow with the text between the CSS minimum and maximum heights
  note.style.height = "auto";
  note.style.height = `${note.scrollHeight + 2}px`;
}

function updatePreview() {
  const text = note.value;
  const empty = !text.trim();
  preview.hidden = empty;
  rendered = empty ? null : renderNote(text, settings(), preview);
  writeStored(DRAFT_KEY, { text, ...settings() });
  update();
}

let frame = 0;
function noteChanged() {
  notice = null;
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(() => { fitNote(); updatePreview(); });
}

// Printer status -------------------------------------------------------------------------------

function formatClock(hoursAndMinutes) {
  const [hours, minutes] = hoursAndMinutes.split(":").map(Number);
  const moment = new Date();
  moment.setHours(hours, minutes, 0, 0);
  return moment.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function describeFaults(faults) {
  const text = (faults || []).join(" ");
  if (/paper empty/.test(text)) return "Out of paper";
  if (/cover open/.test(text)) return "Cover open";
  if (/cutter|error/.test(text)) return "Printer error";
  if (/offline/.test(text)) return "Printer offline";
  return "Printer not connected";
}

function printerSummary() {
  if (printer.phase === "checking") return { text: "Checking the printer…" };
  if (printer.phase === "unreachable") return { text: "Can't reach the printer", tone: "error" };
  if (printer.phase === "forbidden") return { text: "This device isn't allowed to print", tone: "error", blocks: true };
  if (printer.quiet_hours?.active) return { text: `Quiet hours until ${formatClock(printer.quiet_hours.end)}`, blocks: true };
  if (printer.busy) return { text: "Printing another note" };
  if (!printer.ready) return { text: describeFaults(printer.faults), tone: "error" };
  let text = printer.paper_near_end ? "Ready · paper low" : "Ready";
  const remaining = printer.paper_budget?.remaining_mm;
  if (remaining != null && remaining < 1000) text += ` · ${Math.round(remaining)} mm left today`;
  return { text };
}

// One line above the button carries every state: the last outcome, a reason not to print, or
// the printer's status with the note's length.
function update() {
  const summary = printerSummary();
  const tooLong = rendered && rendered.mm + FEED_ALLOWANCE_MM > JOB_LIMIT_MM;
  printButton.disabled = sending || !rendered || summary.blocks || tooLong;
  printButton.textContent = sending ? "Printing…" : DRY_RUN ? "Check (dry run)" : "Print";
  let message = { text: summary.text, tone: summary.tone };
  if (notice) message = { text: notice.message, tone: notice.tone };
  else if (tooLong) message = { text: `Too long for one print (${describeLength(rendered.mm)})`, tone: "error" };
  else if (rendered && !summary.tone) message.text += ` · ${describeLength(rendered.mm)}`;
  line.textContent = message.text === "Ready" && !rendered ? "Printer ready" : message.text;
  line.dataset.tone = message.tone || "";
}

async function refreshStatus() {
  try {
    const response = await fetch("/v1/status", { cache: "no-store" });
    const body = await response.json().catch(() => ({}));
    if (response.status === 403) printer = { phase: "forbidden", message: body.error };
    else printer = response.ok ? { phase: "online", ...body } : { phase: "unreachable" };
  } catch {
    printer = { phase: "unreachable" };
  }
  update();
}

// Printing -------------------------------------------------------------------------------------

function newJobId() {
  const stamp = new Date().toISOString().replace(/[-:]/g, "").replace(/\.\d+Z$/, "Z");
  const random = Array.from(crypto.getRandomValues(new Uint8Array(6)), (byte) => byte.toString(16).padStart(2, "0")).join("");
  return `note-${stamp}-${random}`;
}

function outcomeOf(record, fallback) {
  switch (record?.state) {
    case "usb_transfer_complete":
      return { state: "printed", tone: "", message: `Printed · ${Math.round(record.feed_length_mm)} mm` };
    case "validated":
      return { state: "checked", tone: "", message: "The printer accepted it (dry run). Nothing printed." };
    case "transfer_uncertain":
      return { state: "uncertain", tone: "error", message: "Sent, but the printer didn't confirm it. Check the paper before printing again." };
    default:
      return { state: "not_printed", tone: "error", message: record?.error || fallback || "Not printed." };
  }
}

const pause = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

// After a lost response, ask about the same Job-Id instead of sending the note again.
async function confirmJob(jobId, attempts = 15) {
  let missing = 0;
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    if (attempt) await pause(2000);
    try {
      const response = await fetch(`/v1/jobs/${encodeURIComponent(jobId)}`, { cache: "no-store" });
      if (response.status === 404) {
        missing += 1;
        if (missing >= 3) return { state: "not_printed", tone: "error", message: "The printer never received it. You can print it again." };
        continue;
      }
      if (!response.ok) continue;
      const record = await response.json();
      if (FINAL_STATES.has(record.state)) return outcomeOf(record);
    } catch { /* still unreachable; keep asking */ }
  }
  return { state: "uncertain", tone: "error", message: "Couldn't confirm with the printer. Check the paper before printing again." };
}

function encode(canvas) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("Couldn't prepare the image."))), "image/png");
  });
}

async function submit() {
  if (printButton.disabled || sending || !note.value.trim()) return;
  sending = true;
  notice = null;
  update();
  const text = note.value;
  const options = settings();
  try {
    const canvas = document.createElement("canvas");
    const layout = renderNote(text, options, canvas);
    const body = await encode(canvas);
    const entry = { jobId: newJobId(), text, ...options, mm: Math.round(layout.mm), at: Date.now(), state: "sending" };
    saveRecent(entry);
    const query = new URLSearchParams({ kind: "image" });
    if (layout.rows > DEFAULT_MAXIMUM_ROWS) query.set("maximum_length_mm", String(Math.ceil(layout.mm)));
    if (DRY_RUN) query.set("dry_run", "1");
    let outcome;
    try {
      const response = await fetch(`/v1/jobs?${query}`, {
        method: "POST", headers: { "Job-Id": entry.jobId, "Content-Type": "image/png" }, body,
      });
      const reply = await response.json().catch(() => ({}));
      outcome = reply.record && !FINAL_STATES.has(reply.record.state) ? await confirmJob(entry.jobId) : outcomeOf(reply.record, reply.error);
    } catch {
      outcome = await confirmJob(entry.jobId);
    }
    entry.state = outcome.state;
    saveRecent(entry);
    if (outcome.state === "printed" && note.value === text) {
      note.value = "";
      fitNote();
      updatePreview();
    }
    notice = outcome;
  } catch (error) {
    notice = { message: error.message || "Not printed.", tone: "error" };
  } finally {
    sending = false;
    update();
    renderRecent();
    refreshStatus();
  }
}

// Recent notes ---------------------------------------------------------------------------------

function saveRecent(entry) {
  const entries = readStored(RECENT_KEY, []).filter((item) => item.jobId !== entry.jobId);
  entries.unshift(entry);
  writeStored(RECENT_KEY, entries.slice(0, RECENT_LIMIT));
}

const STATE_LABELS = { sending: "Sending…", not_printed: "Not printed", uncertain: "Unconfirmed", checked: "Dry run" };

function describeWhen(entry) {
  if (STATE_LABELS[entry.state]) return STATE_LABELS[entry.state];
  const moment = new Date(entry.at);
  const today = new Date().toDateString() === moment.toDateString();
  return today ? moment.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : moment.toLocaleDateString([], { month: "short", day: "numeric" });
}

function renderRecent() {
  const entries = readStored(RECENT_KEY, []);
  recentSection.hidden = entries.length === 0;
  recentList.replaceChildren(...entries.map((entry) => {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    const snippet = document.createElement("span");
    snippet.className = "snippet";
    snippet.textContent = entry.text.split("\n").find((line) => line.trim())?.trim() || "";
    const when = document.createElement("span");
    when.className = "when";
    when.textContent = describeWhen(entry);
    if (entry.state === "not_printed" || entry.state === "uncertain") when.dataset.tone = "error";
    button.append(snippet, when);
    button.addEventListener("click", () => {
      note.value = entry.text;
      applySettings(entry);
      noteChanged();
      window.scrollTo({ top: 0, behavior: "smooth" });
    });
    item.append(button);
    return item;
  }));
}

// A note still marked "sending" was interrupted when the page closed. Ask the server once.
async function resolvePendingNotes() {
  for (const entry of readStored(RECENT_KEY, []).filter((item) => item.state === "sending")) {
    try {
      const response = await fetch(`/v1/jobs/${encodeURIComponent(entry.jobId)}`, { cache: "no-store" });
      if (response.status === 404) saveRecent({ ...entry, state: "not_printed" });
      else if (response.ok) {
        const record = await response.json();
        if (FINAL_STATES.has(record.state)) saveRecent({ ...entry, state: outcomeOf(record).state });
      }
    } catch { /* unreachable: leave it pending and ask again next time */ }
  }
  renderRecent();
}

// Start ----------------------------------------------------------------------------------------

const draft = readStored(DRAFT_KEY, null);
if (draft) {
  note.value = draft.text || "";
  applySettings(draft);
}
note.addEventListener("input", noteChanged);
controls.addEventListener("change", noteChanged);
controls.addEventListener("submit", (event) => event.preventDefault());
printButton.addEventListener("click", submit);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshStatus(); });
setInterval(() => { if (!document.hidden) refreshStatus(); }, STATUS_INTERVAL_MS);
fitNote();
updatePreview();
refreshStatus();
resolvePendingNotes();
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/service-worker.js").catch(() => {});
