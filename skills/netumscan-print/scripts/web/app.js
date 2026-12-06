// Bedside Printer: render a note (text and an optional picture) in the browser into the exact
// 1-bit, 576-dot image the printer prints, then send it to this print server. The server
// re-prepares the PNG and enforces policy.
"use strict";

const DOTS = 576;                 // printable width in printer dots (72 mm at 8 dots/mm)
const MARGIN = 20;                // dots on each side of text
const TOP = 14;                   // dots above the first line of a note without a picture
const PICTURE_GAP = 18;           // dots between a picture and the text below it
const BOTTOM = 22;                // dots below the last line
const DEFAULT_MAXIMUM_ROWS = 4096; // helper default; longer jobs pass maximum_length_mm
const JOB_LIMIT_MM = 5000;        // server default per-job limit for this kind of sender
const FEED_ALLOWANCE_MM = 12;     // the server adds this to every job's paper cost
const CANVAS_AREA_LIMIT = 16e6;   // stay below iOS Safari's canvas area ceiling
const PICTURE_MAXIMUM_ROWS = 24000; // 3 m of picture; longer images are refused before rendering
const SIZES = { S: 24, M: 32, L: 44, XL: 64 }; // font size in dots; 24 dots is about 8.5 pt
const HEADING_SCALE = 1.3;
const FACES = {
  plain: { stack: 'system-ui, -apple-system, "Helvetica Neue", Arial, sans-serif', weight: 500 },
  cute: { stack: '"Chalkboard SE", "Comic Sans MS", "Marker Felt", cursive', weight: 400 },
  typewriter: { stack: '"American Typewriter", "Courier New", Courier, monospace', weight: 400 },
};
// Photo tones tuned by eye on this printer (Print Composer, Dec 3): a grey mix that keeps blue and
// green areas light, gentle local contrast, a mid-tone lift for thermal dot gain, firm sharpening,
// then Atkinson dithering, which keeps highlights clean.
const PHOTO = {
  greyWeights: [0.25, 0.40, 0.35],
  cutoffLow: 0.01, cutoffHigh: 0.005,
  localContrast: { radius: 24, amount: 0.35, threshold: 0 },
  midtoneLift: 1.35,
  sharpening: { radius: 1.6, amount: 1.4, threshold: 2 },
};
const TEXT_THRESHOLD = 150;       // note text
const CRISP_THRESHOLD = 185;      // crisp pictures: high enough to keep grey and anti-aliased text solid
const BRIGHTNESS_LEVELS = [-2, -1, 0, 1, 2];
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
const pictureInput = element("picture-input");
const pictureSettings = element("picture-settings");
const thumbnail = element("thumbnail");
const removePictureButton = element("remove-picture");
const pictureButton = element("picture-button");
const pictureMenu = element("picture-menu");
const darkerButton = element("darker");
const lighterButton = element("lighter");
const checklistButton = element("checklist");
const composer = element("composer");
const formatButton = element("format");
const textSettings = element("text-settings");
const printLabel = element("print-label");
const measurer = document.createElement("canvas").getContext("2d");

let printer = { phase: "checking" };
let sending = false;
let rendered = null;
let notice = null; // the last print's outcome; it stays until the note changes
// The attached picture: its colour source at printer width, and the 1-bit rendering for the
// current style and brightness, cached so typing never re-dithers the picture.
let picture = null; // { source: ImageData, blob: Blob, style, brightness, bits: ImageData|null, url }

// Storage --------------------------------------------------------------------------------------

function readStored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}

function writeStored(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* private mode: keep working */ }
}

// Pictures are too large for localStorage; they live in IndexedDB, keyed "draft" or by Job-Id.
const pictureStore = (() => {
  let opening = null;
  function open() {
    if (!("indexedDB" in window)) return Promise.reject(new Error("IndexedDB unavailable"));
    opening ??= new Promise((resolve, reject) => {
      const request = indexedDB.open("bedside-printer", 1);
      request.onupgradeneeded = () => request.result.createObjectStore("pictures");
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return opening;
  }
  async function run(mode, action) {
    const database = await open();
    return new Promise((resolve, reject) => {
      const transaction = database.transaction("pictures", mode);
      const request = action(transaction.objectStore("pictures"));
      transaction.oncomplete = () => resolve(request?.result);
      transaction.onerror = () => reject(transaction.error);
      transaction.onabort = () => reject(transaction.error);
    });
  }
  return {
    get: (key) => run("readonly", (store) => store.get(key)).catch(() => undefined),
    put: (key, value) => run("readwrite", (store) => store.put(value, key)).catch(() => undefined),
    remove: (key) => run("readwrite", (store) => store.delete(key)).catch(() => undefined),
    keys: () => run("readonly", (store) => store.getAllKeys()).catch(() => []),
  };
})();

function settings() {
  return { face: controls.face.value, size: controls.size.value, align: controls.align.value };
}

function applySettings(saved) {
  for (const name of ["face", "size", "align"]) {
    const input = saved && controls.querySelector(`input[name="${name}"][value="${saved[name]}"]`);
    if (input) input.checked = true;
  }
}

// Note layout ----------------------------------------------------------------------------------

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

// A line of the note is a heading ("# "), a checklist item ("[ ] ", "[x] "), a bullet ("- "),
// or plain text.
const CHECKBOX = /^\s*(?:[-*•]\s+)?\[( |x|X)?\]\s?/;
const CHECK_SYMBOL = /^\s*([☐☑☒])\s?/;
const BULLET = /^\s*[-*•]\s+/;
const HEADING = /^\s*#{1,3}\s+/;

function classify(paragraph) {
  let match = paragraph.match(CHECKBOX);
  if (match) return { kind: "box", checked: Boolean(match[1]?.trim()), text: paragraph.slice(match[0].length) };
  match = paragraph.match(CHECK_SYMBOL);
  if (match) return { kind: "box", checked: match[1] !== "☐", text: paragraph.slice(match[0].length) };
  match = paragraph.match(BULLET);
  if (match) return { kind: "bullet", text: paragraph.slice(match[0].length) };
  match = paragraph.match(HEADING);
  if (match) return { kind: "heading", text: paragraph.slice(match[0].length) };
  return { kind: "text", text: paragraph };
}

// Lays the note out in printer dots. Each line records its font, x indent, baseline and marker.
function layoutNote(text, options) {
  const face = FACES[options.face] || FACES.plain;
  const size = SIZES[options.size] || SIZES.M;
  const fonts = {
    body: { css: (scale) => `${face.weight} ${size * scale}px ${face.stack}`, size, lineHeight: Math.round(size * 1.32) },
    heading: {
      css: (scale) => `700 ${Math.round(size * HEADING_SCALE) * scale}px ${face.stack}`,
      size: Math.round(size * HEADING_SCALE), lineHeight: Math.round(size * HEADING_SCALE * 1.28),
    },
  };
  const width = DOTS - 2 * MARGIN;
  const indent = { box: Math.round(size * 1.05), bullet: Math.round(size * 0.85) };
  const paragraphs = text.replace(/\r\n?/g, "\n").replace(/\t/g, "    ").split("\n");
  while (paragraphs.length && !paragraphs[paragraphs.length - 1].trim()) paragraphs.pop();
  while (paragraphs.length && !paragraphs[0].trim()) paragraphs.shift();

  const lines = [];
  let y = 0;
  for (const paragraph of paragraphs) {
    if (!paragraph.trim()) {
      lines.push({ kind: "blank" });
      y += fonts.body.lineHeight;
      continue;
    }
    const item = classify(paragraph);
    const font = item.kind === "heading" ? fonts.heading : fonts.body;
    const offset = indent[item.kind] || 0;
    measurer.font = font.css(2);
    const wrapped = item.text.trim() || item.kind === "box" || item.kind === "bullet"
      ? wrapParagraph(measurer, item.kind === "text" ? item.text : item.text.trim(), (width - offset) * 2)
      : [""];
    wrapped.forEach((piece, index) => {
      lines.push({
        kind: item.kind, text: piece, font, offset,
        marker: index === 0 && (item.kind === "box" || item.kind === "bullet") ? item.kind : null,
        checked: item.checked, baseline: y + font.size,
      });
      y += font.lineHeight;
    });
  }
  return { lines, height: y };
}

function drawMarker(context, entry, x, baseline, scale) {
  const size = entry.font.size * scale;
  context.save();
  if (entry.marker === "bullet") {
    context.beginPath();
    context.arc(x + size * 0.28, baseline - size * 0.3, size * 0.11, 0, Math.PI * 2);
    context.fill();
  } else {
    const side = Math.round(size * 0.64);
    const stroke = Math.max(2 * scale, Math.round(size / 13));
    const top = Math.round(baseline - size * 0.66);
    context.lineWidth = stroke;
    context.strokeRect(x + stroke / 2, top + stroke / 2, side - stroke, side - stroke);
    if (entry.checked) {
      context.lineWidth = stroke * 1.15;
      context.lineCap = "round";
      context.lineJoin = "round";
      context.beginPath();
      context.moveTo(x + side * 0.24, top + side * 0.52);
      context.lineTo(x + side * 0.44, top + side * 0.72);
      context.lineTo(x + side * 0.78, top + side * 0.28);
      context.stroke();
    }
  }
  context.restore();
}

// Text is thresholded; coloured pixels (emoji) are Atkinson-dithered so they keep their shading.
function quantizeText(context, top, width, height) {
  if (height <= 0) return;
  const image = context.getImageData(0, top, width, height);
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
      const value = old < (coloured[index] ? 128 : TEXT_THRESHOLD) ? 0 : 255;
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
  context.putImageData(image, 0, top);
}

// Renders the whole print into `target` and returns its length. The picture's dots are pasted
// after the text is reduced, so they stay exactly as dithered.
function renderNote(text, options, target) {
  const layout = layoutNote(text, options);
  const pictureRows = picture ? picture.source.height : 0;
  const hasText = layout.lines.length > 0;
  const textTop = pictureRows + (hasText ? (picture ? PICTURE_GAP : TOP) : 0);
  const rows = Math.max(1, textTop + (hasText ? layout.height + BOTTOM : 0));
  const scale = DOTS * 2 * rows * 2 > CANVAS_AREA_LIMIT ? 1 : 2; // draw at 2x, then reduce, for clean edges

  target.width = DOTS;
  target.height = rows;
  const output = target.getContext("2d", { willReadFrequently: true });
  output.fillStyle = "#fff";
  output.fillRect(0, 0, DOTS, rows);

  if (hasText) {
    const textRows = rows - textTop;
    const large = document.createElement("canvas");
    large.width = DOTS * scale;
    large.height = textRows * scale;
    const drawing = large.getContext("2d");
    drawing.fillStyle = "#fff";
    drawing.fillRect(0, 0, large.width, large.height);
    drawing.fillStyle = "#000";
    drawing.strokeStyle = "#000";
    drawing.textBaseline = "alphabetic";
    const centred = options.align === "center";
    for (const entry of layout.lines) {
      if (entry.kind === "blank") continue;
      const baseline = (entry.baseline) * scale;
      drawing.font = entry.font.css(scale);
      const listItem = entry.kind === "box" || entry.kind === "bullet";
      if (centred && !listItem) {
        drawing.textAlign = "center";
        drawing.fillText(entry.text.trim(), large.width / 2, baseline);
      } else {
        drawing.textAlign = "left";
        if (entry.marker) drawMarker(drawing, entry, MARGIN * scale, baseline, scale);
        drawing.fillText(entry.text, (MARGIN + entry.offset) * scale, baseline);
      }
    }
    output.imageSmoothingEnabled = true;
    output.imageSmoothingQuality = "high";
    output.drawImage(large, 0, textTop, DOTS, textRows);
    quantizeText(output, textTop, DOTS, textRows);
  }
  if (picture) output.putImageData(pictureBits(), 0, 0);
  return { rows, mm: rows / 8 };
}

// Pictures --------------------------------------------------------------------------------------

function boxSizes(sigma, passes = 3) { // box widths whose repeated blur approximates a Gaussian
  const ideal = Math.sqrt((12 * sigma * sigma) / passes + 1);
  let lower = Math.floor(ideal);
  if (lower % 2 === 0) lower -= 1;
  const upper = lower + 2;
  const count = Math.round((12 * sigma * sigma - passes * lower * lower - 4 * passes * lower - 3 * passes) / (-4 * lower - 4));
  return Array.from({ length: passes }, (_, index) => (index < count ? lower : upper));
}

function boxBlurPass(source, target, width, height, radius, horizontal) {
  const span = radius * 2 + 1;
  const outer = horizontal ? height : width;
  const inner = horizontal ? width : height;
  const step = horizontal ? 1 : width;
  for (let o = 0; o < outer; o += 1) {
    const base = horizontal ? o * width : o;
    let sum = 0;
    for (let k = -radius; k <= radius; k += 1) sum += source[base + Math.min(Math.max(k, 0), inner - 1) * step];
    for (let i = 0; i < inner; i += 1) {
      target[base + i * step] = sum / span;
      const add = Math.min(i + radius + 1, inner - 1);
      const drop = Math.max(i - radius, 0);
      sum += source[base + add * step] - source[base + drop * step];
    }
  }
}

function gaussianBlur(values, width, height, sigma) {
  let source = Float32Array.from(values);
  let target = new Float32Array(values.length);
  for (const box of boxSizes(sigma)) {
    const radius = (box - 1) / 2;
    if (radius < 1) continue;
    boxBlurPass(source, target, width, height, radius, true);
    boxBlurPass(target, source, width, height, radius, false);
  }
  return source;
}

function unsharp(values, width, height, { radius, amount, threshold }) {
  const blurred = gaussianBlur(values, width, height, radius);
  for (let index = 0; index < values.length; index += 1) {
    const difference = values[index] - blurred[index];
    if (Math.abs(difference) >= threshold) values[index] = Math.min(255, Math.max(0, values[index] + difference * amount));
  }
}

function autocontrast(values, low, high) {
  const histogram = new Uint32Array(256);
  for (const value of values) histogram[Math.round(value)] += 1;
  const total = values.length;
  let darkest = 0, lightest = 255;
  for (let cut = 0; darkest < 255 && cut + histogram[darkest] <= total * low; darkest += 1) cut += histogram[darkest];
  for (let cut = 0; lightest > 0 && cut + histogram[lightest] <= total * high; lightest -= 1) cut += histogram[lightest];
  if (lightest <= darkest) return;
  const range = lightest - darkest;
  for (let index = 0; index < values.length; index += 1) {
    values[index] = Math.min(255, Math.max(0, ((values[index] - darkest) * 255) / range));
  }
}

function atkinson(values, width, height) {
  const output = new Uint8Array(values.length);
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const index = y * width + x;
      const old = values[index];
      const value = old >= 128 ? 255 : 0;
      output[index] = value;
      const error = (old - value) / 8;
      if (!error) continue;
      if (x + 1 < width) values[index + 1] += error;
      if (x + 2 < width) values[index + 2] += error;
      if (y + 1 < height) {
        const below = index + width;
        if (x) values[below - 1] += error;
        values[below] += error;
        if (x + 1 < width) values[below + 1] += error;
        if (y + 2 < height) values[below + width] += error;
      }
    }
  }
  return output;
}

function greyOf(source, weights) {
  const { data } = source;
  const total = weights[0] + weights[1] + weights[2];
  const values = new Float32Array(source.width * source.height);
  for (let index = 0, offset = 0; index < values.length; index += 1, offset += 4) {
    const alpha = data[offset + 3] / 255; // transparent areas print as paper
    const grey = (data[offset] * weights[0] + data[offset + 1] * weights[1] + data[offset + 2] * weights[2]) / total;
    values[index] = grey * alpha + 255 * (1 - alpha);
  }
  return values;
}

function median(values) {
  const histogram = new Uint32Array(256);
  for (const value of values) histogram[Math.round(value)] += 1;
  for (let level = 0, count = 0; level < 256; level += 1) {
    count += histogram[level];
    if (count >= values.length / 2) return level;
  }
  return 255;
}

// Photo: tuned tones and Atkinson dithering. Crisp: a plain threshold for screenshots, documents
// and drawings; a mostly dark picture (a dark-mode screenshot) is inverted so it prints as dark
// text on paper instead of a block of black.
function ditherPicture(source, style, brightness) {
  const { width, height } = source;
  let bits;
  if (style === "photo") {
    const values = greyOf(source, PHOTO.greyWeights);
    autocontrast(values, PHOTO.cutoffLow, PHOTO.cutoffHigh);
    unsharp(values, width, height, PHOTO.localContrast);
    const exponent = (1 / PHOTO.midtoneLift) * 2 ** (-brightness / 2);
    for (let index = 0; index < values.length; index += 1) values[index] = 255 * (values[index] / 255) ** exponent;
    unsharp(values, width, height, PHOTO.sharpening);
    bits = atkinson(values, width, height);
  } else {
    const values = greyOf(source, [0.299, 0.587, 0.114]);
    const invert = median(values) < 96;
    const threshold = CRISP_THRESHOLD - brightness * 28;
    bits = new Uint8Array(values.length);
    for (let index = 0; index < values.length; index += 1) {
      const value = invert ? 255 - values[index] : values[index];
      bits[index] = value < threshold ? 0 : 255;
    }
  }
  const image = new ImageData(width, height);
  for (let index = 0, offset = 0; index < bits.length; index += 1, offset += 4) {
    image.data[offset] = image.data[offset + 1] = image.data[offset + 2] = bits[index];
    image.data[offset + 3] = 255;
  }
  return image;
}

function pictureBits() {
  picture.bits ??= ditherPicture(picture.source, picture.style, picture.brightness);
  return picture.bits;
}

// Screenshots and documents are mostly flat white or black; photos rarely are.
function suggestStyle(source) {
  const values = greyOf(source, [0.299, 0.587, 0.114]);
  let flat = 0;
  for (const value of values) if (value > 235 || value < 22) flat += 1;
  return flat / values.length > 0.45 ? "crisp" : "photo";
}

async function decodeImage(blob) {
  if ("createImageBitmap" in window) {
    try { return await createImageBitmap(blob, { imageOrientation: "from-image" }); } catch { /* fall back below */ }
  }
  const url = URL.createObjectURL(blob);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return image;
  } finally {
    URL.revokeObjectURL(url);
  }
}

// Scales the picture to printer width in halving steps, which keeps fine detail without aliasing.
function scaleToPrinterWidth(image) {
  const sourceWidth = image.width, sourceHeight = image.height;
  if (!sourceWidth || !sourceHeight) throw new Error("That picture couldn't be read.");
  const height = Math.max(1, Math.round((sourceHeight * DOTS) / sourceWidth));
  if (height > PICTURE_MAXIMUM_ROWS) throw new Error("That picture is too long to print.");
  let current = image, width = sourceWidth, currentHeight = sourceHeight;
  while (width / 2 >= DOTS * 1.5 && (width / 2) * (currentHeight / 2) * 4 < CANVAS_AREA_LIMIT * 4) {
    const step = document.createElement("canvas");
    step.width = Math.round(width / 2);
    step.height = Math.round(currentHeight / 2);
    const context = step.getContext("2d");
    context.imageSmoothingQuality = "high";
    context.drawImage(current, 0, 0, step.width, step.height);
    current = step; width = step.width; currentHeight = step.height;
  }
  const canvas = document.createElement("canvas");
  canvas.width = DOTS;
  canvas.height = height;
  const context = canvas.getContext("2d", { willReadFrequently: true });
  context.imageSmoothingQuality = "high";
  context.drawImage(current, 0, 0, DOTS, height);
  return canvas;
}

function canvasBlob(canvas, type = "image/png") {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("Couldn't prepare the image."))), type);
  });
}

// Loads a picture from a stored or chosen blob. `saved` carries its style and brightness.
async function loadPicture(blob, saved) {
  const image = await decodeImage(blob);
  const canvas = scaleToPrinterWidth(image); // a stored picture is already 576 wide: drawn 1:1
  image.close?.();
  const source = canvas.getContext("2d", { willReadFrequently: true }).getImageData(0, 0, canvas.width, canvas.height);
  const stored = saved ? blob : await canvasBlob(canvas);
  const style = saved?.style === "photo" || saved?.style === "crisp" ? saved.style : suggestStyle(source);
  const brightness = BRIGHTNESS_LEVELS.includes(saved?.brightness) ? saved.brightness : 0;
  return { source, blob: stored, style, brightness, bits: null };
}

function showPicture() {
  if (thumbnail.src) URL.revokeObjectURL(thumbnail.src);
  pictureSettings.hidden = !picture;
  thumbnail.hidden = !picture;
  composer.classList.toggle("with-picture", Boolean(picture));
  setPictureMenu(false);
  pictureButton.setAttribute("aria-label", picture ? "Picture options" : "Add a picture");
  if (picture) pictureButton.setAttribute("aria-haspopup", "menu");
  else { pictureButton.removeAttribute("aria-haspopup"); pictureButton.removeAttribute("aria-expanded"); }
  note.placeholder = picture ? "Add a caption…" : "Write a note…";
  fitNote(); // a caption field starts at one line; a note field at three
  if (!picture) { thumbnail.removeAttribute("src"); return; }
  const step = BRIGHTNESS_LEVELS.indexOf(picture.brightness);
  element("brightness-value").textContent = `${step + 1} of ${BRIGHTNESS_LEVELS.length}`;
  [...element("brightness-level").children].forEach((dot, index) => dot.classList.toggle("on", index <= step));
  thumbnail.src = URL.createObjectURL(picture.blob);
  const style = controls.querySelector(`input[name="picture-style"][value="${picture.style}"]`);
  if (style) style.checked = true;
  darkerButton.disabled = picture.brightness <= BRIGHTNESS_LEVELS[0];
  lighterButton.disabled = picture.brightness >= BRIGHTNESS_LEVELS[BRIGHTNESS_LEVELS.length - 1];
}

const FACE_NAMES = { plain: "Plain", cute: "Cute", typewriter: "Typewriter" };
function showFormat() {
  const current = settings();
  element("format-summary").textContent = `${FACE_NAMES[current.face] || "Plain"} · ${current.size}`;
}

function saveDraftPicture() {
  if (picture) pictureStore.put("draft", { blob: picture.blob, style: picture.style, brightness: picture.brightness });
  else pictureStore.remove("draft");
}

async function attachPicture(blob) {
  if (!blob || !/^image\//.test(blob.type || "image/")) return;
  notice = { message: "Preparing the picture…", tone: "" };
  update();
  try {
    picture = await loadPicture(blob, null);
    notice = null;
    saveDraftPicture();
  } catch (error) {
    notice = { message: error.message || "That picture couldn't be read.", tone: "error" };
  }
  showPicture();
  updatePreview();
}

function removePicture() {
  picture = null;
  notice = null;
  saveDraftPicture();
  showPicture();
  updatePreview();
}

function changePicture(changes) {
  if (!picture) return;
  picture = { ...picture, ...changes, bits: null }; // a new object, so a print in flight keeps its own
  notice = null;
  saveDraftPicture();
  showPicture();
  updatePreview();
}

// Editor ----------------------------------------------------------------------------------------

function describeLength(mm) {
  return mm >= 1000 ? `${(mm / 1000).toFixed(2)} m` : `${Math.round(mm)} mm`;
}

function fitNote() { // grow with the text between the CSS minimum and maximum heights
  note.style.height = "auto";
  note.style.height = `${note.scrollHeight}px`;
}

function hasContent() {
  return Boolean(note.value.trim() || picture);
}

function updatePreview() {
  const text = note.value;
  preview.hidden = !hasContent();
  rendered = hasContent() ? renderNote(text, settings(), preview) : null;
  writeStored(DRAFT_KEY, { text, ...settings() });
  update();
}

let frame = 0;
function noteChanged() {
  notice = null;
  fitNote();
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(updatePreview);
}

// Turns the selected lines into checklist items, or back into plain lines if they all are.
function toggleChecklist() {
  const value = note.value;
  const start = value.lastIndexOf("\n", note.selectionStart - 1) + 1;
  const endBreak = value.indexOf("\n", note.selectionEnd);
  const end = endBreak === -1 ? value.length : endBreak;
  const lines = value.slice(start, end).split("\n");
  const allItems = lines.every((text) => !text.trim() || CHECKBOX.test(text));
  const changed = lines.map((text) => {
    if (allItems) return text.replace(CHECKBOX, "");
    if (!text.trim() && lines.length > 1) return text;
    return CHECKBOX.test(text) ? text : `[ ] ${text.replace(BULLET, "")}`;
  }).join("\n");
  note.focus();
  note.setRangeText(changed, start, end, "end");
  noteChanged();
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
  printLabel.textContent = sending ? "Printing…" : DRY_RUN ? "Check (dry run)" : "Print";
  let message = { text: summary.text, tone: summary.tone };
  if (notice) message = { text: notice.message, tone: notice.state === "printed" ? "printed" : notice.tone };
  else if (tooLong) message = { text: `Too long for one print (${describeLength(rendered.mm)})`, tone: "error" };
  else if (!rendered && summary.text === "Ready") message.text = "Ready · add a note or picture";
  else if (rendered && !summary.tone) message.text += ` · ${describeLength(rendered.mm)}`;
  line.textContent = message.text;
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

async function submit() {
  if (printButton.disabled || sending || !hasContent()) return;
  sending = true;
  notice = null;
  update();
  const text = note.value;
  const options = settings();
  const printedPicture = picture;
  try {
    const canvas = document.createElement("canvas");
    const layout = renderNote(text, options, canvas);
    const body = await canvasBlob(canvas);
    const entry = {
      jobId: newJobId(), text, ...options, mm: Math.round(layout.mm), at: Date.now(), state: "sending",
      picture: printedPicture ? { style: printedPicture.style, brightness: printedPicture.brightness } : null,
    };
    if (printedPicture) await pictureStore.put(entry.jobId, { blob: printedPicture.blob, style: printedPicture.style, brightness: printedPicture.brightness });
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
    if (outcome.state === "printed" && note.value === text && picture === printedPicture) {
      note.value = "";
      picture = null;
      saveDraftPicture();
      showPicture();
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
  const kept = entries.slice(0, RECENT_LIMIT);
  writeStored(RECENT_KEY, kept);
  for (const dropped of entries.slice(RECENT_LIMIT)) if (dropped.picture) pictureStore.remove(dropped.jobId);
}

const STATE_LABELS = { sending: "Sending…", not_printed: "Not printed", uncertain: "Unconfirmed", checked: "Dry run" };

function describeWhen(entry) {
  if (STATE_LABELS[entry.state]) return STATE_LABELS[entry.state];
  const moment = new Date(entry.at);
  const today = new Date().toDateString() === moment.toDateString();
  return today ? moment.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
    : moment.toLocaleDateString([], { month: "short", day: "numeric" });
}

function snippetOf(entry) {
  const first = entry.text.split("\n").find((text) => text.trim())?.trim() || "";
  const plain = first ? classify(first).text.trim() || first : "";
  return plain || (entry.picture ? "Picture" : "");
}

async function reuse(entry) {
  note.value = entry.text;
  applySettings(entry);
  showFormat();
  const stored = entry.picture ? await pictureStore.get(entry.jobId) : null;
  picture = stored ? await loadPicture(stored.blob, stored).catch(() => null) : null;
  saveDraftPicture();
  showPicture();
  noteChanged();
  if (entry.picture && !picture) notice = { message: "The picture from that note is no longer saved.", tone: "error" };
  window.scrollTo({ top: 0, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
}

// Picture notes show their picture, small and grey, before the time.
async function showRecentPicture(entry, holder) {
  const stored = await pictureStore.get(entry.jobId);
  if (!stored?.blob) return;
  const image = document.createElement("img");
  image.className = "recent-thumbnail";
  image.alt = "";
  image.src = URL.createObjectURL(stored.blob);
  image.addEventListener("load", () => URL.revokeObjectURL(image.src), { once: true });
  holder.replaceChildren(image);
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
    snippet.textContent = snippetOf(entry);
    button.append(snippet);
    if (entry.picture) {
      const holder = document.createElement("span");
      holder.className = "recent-picture";
      holder.setAttribute("aria-label", "With picture");
      holder.setAttribute("role", "img");
      holder.innerHTML = '<svg viewBox="0 0 20 20" aria-hidden="true"><rect x="2.5" y="4" width="15" height="12" rx="2"/><path d="M2.5 13.5l4-4 3.5 3.5 2.5-2.5 5 4.5"/></svg>';
      button.append(holder);
      showRecentPicture(entry, holder);
    }
    const when = document.createElement("span");
    when.className = "when";
    when.textContent = describeWhen(entry);
    if (entry.state === "not_printed" || entry.state === "uncertain") when.dataset.tone = "error";
    button.append(when);
    button.addEventListener("click", () => reuse(entry));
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

// Pictures that no draft or recent note refers to are removed.
async function prunePictures() {
  const wanted = new Set(["draft", ...readStored(RECENT_KEY, []).filter((entry) => entry.picture).map((entry) => entry.jobId)]);
  for (const key of await pictureStore.keys()) if (!wanted.has(key)) pictureStore.remove(key);
}

// Start ----------------------------------------------------------------------------------------

function firstImage(items) {
  for (const item of items || []) {
    const file = item.kind === "file" ? item.getAsFile() : item;
    if (file && /^image\//.test(file.type)) return file;
  }
  return null;
}

async function start() {
  const draft = readStored(DRAFT_KEY, null);
  if (draft) {
    note.value = draft.text || "";
    applySettings(draft);
  }
  showFormat();
  const storedPicture = await pictureStore.get("draft");
  if (storedPicture?.blob) picture = await loadPicture(storedPicture.blob, storedPicture).catch(() => null);
  showPicture();
  fitNote();
  updatePreview();
  renderRecent();
  refreshStatus();
  resolvePendingNotes();
  prunePictures();
}

function setFormatting(open) {
  textSettings.hidden = !open;
  formatButton.setAttribute("aria-expanded", String(open));
}

window.addEventListener("resize", fitNote);
note.addEventListener("input", noteChanged);
formatButton.addEventListener("click", () => setFormatting(textSettings.hidden));
composer.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !textSettings.hidden) {
    setFormatting(false);
    formatButton.focus();
  }
});
// Keep the target under the finger until activation. Safari may blur the field
// without focusing the button, and closing the settings would move that button.
let pointerActivation = false;
document.addEventListener("pointerdown", () => { pointerActivation = true; }, true);
document.addEventListener("pointercancel", () => { pointerActivation = false; });
document.addEventListener("pointerup", () => {
  setTimeout(() => { pointerActivation = false; }, 0);
});
composer.addEventListener("focusout", (event) => {
  if (!pointerActivation && !composer.contains(event.relatedTarget)) setFormatting(false);
});
document.addEventListener("click", (event) => {
  pointerActivation = false;
  if (!composer.contains(event.target)) setFormatting(false);
});
controls.addEventListener("change", (event) => {
  if (event.target.name === "picture-style") changePicture({ style: event.target.value });
  else if (["face", "size", "align"].includes(event.target.name)) { showFormat(); noteChanged(); }
});
controls.addEventListener("submit", (event) => event.preventDefault());
pictureInput.addEventListener("change", () => {
  const [file] = pictureInput.files;
  pictureInput.value = "";
  attachPicture(file);
});
// With no picture, the dock button opens the picker. With one, it opens a menu: Replace or Remove.
function setPictureMenu(open) {
  pictureMenu.hidden = !open;
  if (picture) pictureButton.setAttribute("aria-expanded", String(open));
}
pictureButton.addEventListener("click", () => {
  if (!picture) { pictureInput.click(); return; }
  setPictureMenu(pictureMenu.hidden);
  if (!pictureMenu.hidden) pictureMenu.querySelector("button").focus();
});
element("replace-picture").addEventListener("click", () => { setPictureMenu(false); pictureInput.click(); });
removePictureButton.addEventListener("click", () => { setPictureMenu(false); removePicture(); pictureButton.focus(); });
element("picture-control").addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !pictureMenu.hidden) { setPictureMenu(false); pictureButton.focus(); }
});
document.addEventListener("click", (event) => {
  if (!pictureMenu.hidden && !element("picture-control").contains(event.target)) setPictureMenu(false);
});
darkerButton.addEventListener("click", () => changePicture({ brightness: Math.max(BRIGHTNESS_LEVELS[0], picture.brightness - 1) }));
lighterButton.addEventListener("click", () => changePicture({ brightness: Math.min(BRIGHTNESS_LEVELS.at(-1), picture.brightness + 1) }));
checklistButton.addEventListener("click", toggleChecklist);
document.addEventListener("paste", (event) => {
  const file = firstImage(event.clipboardData?.items);
  if (!file) return;
  event.preventDefault();
  attachPicture(file);
});
document.addEventListener("dragover", (event) => { if (event.dataTransfer?.types?.includes("Files")) event.preventDefault(); });
document.addEventListener("drop", (event) => {
  const file = firstImage(event.dataTransfer?.files);
  if (!file) return;
  event.preventDefault();
  attachPicture(file);
});
printButton.addEventListener("click", submit);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshStatus(); });
setInterval(() => { if (!document.hidden) refreshStatus(); }, STATUS_INTERVAL_MS);
start();
