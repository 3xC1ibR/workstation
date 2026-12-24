"use strict";
// User amendments to a version's change plans: include or skip a proposed change, amend its target or
// proposed state, attach a note for the agent, or add a change. Amendments autosave to the service and
// accompany the user's next Approve, Done or Reply response. Earlier versions render saved amendments read-only.
(() => {
  const configuration = JSON.parse(document.getElementById("status-configuration")?.textContent || "{}");
  const connection = configuration.plan_edits;
  const controls = window.StatusControls;
  if (!connection || !controls) return;
  const {make, request} = controls;
  // Each kind of change is a plain noun, so it never reads as a command or shares a word with a control.
  const KINDS = {add: "Addition", modify: "Update", replace: "Replacement", remove: "Removal", unchanged: "No change"};
  const KIND_PLURALS = {add: "additions", modify: "updates", replace: "replacements", remove: "removals"};
  const PAIRED_LIMIT = 28;            // reference values this short stand side by side in an edit form

  // ---- Word-level comparison
  // Two values are compared word by word, the way a word processor's suggestion mode marks a revision: each changed
  // stretch reads as its deleted words, struck, then its inserted words, underlined. Rewritten sentences are not
  // marked, because a diff of two unrelated sentences is noise; the summary carries their meaning and the full values
  // are one tap away. A user's edit is marked more readily than an agent's rewrite, since the user knows what was
  // there. Values of a few words always read as "from, to" (a time, an amount, a count). A change of punctuation or
  // spacing alone is never marked.
  const SHORT_VALUE = 6;               // words: values this short always compare, as a struck value then its new value
  const EDIT_MARKING = {hunks: 4, similarity: .35, loose: 2};      // the user's words against the agent's proposal
  const PROPOSAL_MARKING = {hunks: 3, similarity: .5, loose: 0};   // an agent's proposed value against the current one
  const SHARED_WORDS = 3;              // a marked revision keeps at least this many words of the original
  // A number keeps the marks that change its meaning (its sign, currency and percent), and a comparison sign counts as
  // a word, so "5%" to "-5%" and "> 5" to "< 5" are marked. Other punctuation never is.
  const hasWord = text => /[\p{L}\p{N}<>=≤≥±]/u.test(text);
  function tokenize(text) {
    const tokens = [];
    for (const token of text.match(/\s+|\p{Sc}?\p{N}+(?:[.:,]\p{N}+)*%?|[\p{L}\p{N}_'’]+|[^\s\p{L}\p{N}_]/gu) || []) {
      const last = tokens.length - 1;
      const signed = /^[-−+]$/.test(tokens[last] || "") && (last === 0 || /^\s/.test(tokens[last - 1])) && /^\p{Sc}?\p{N}/u.test(token);
      if (signed) tokens[last] += token;
      else tokens.push(token);
    }
    return tokens;
  }
  const wordsOf = text => tokenize(text.toLowerCase()).filter(hasWord);

  // Shared words over all words (Dice), counting repeats once each.
  function similarity(a, b) {
    const x = wordsOf(a), y = wordsOf(b);
    if (!x.length || !y.length) return x.length === y.length ? 1 : 0;
    const counts = new Map();
    for (const word of x) counts.set(word, (counts.get(word) || 0) + 1);
    let shared = 0;
    for (const word of y) {
      if (counts.get(word)) { shared += 1; counts.set(word, counts.get(word) - 1); }
    }
    return (2 * shared) / (x.length + y.length);
  }

  // Longest common subsequence of two token lists as ["eq" | "del" | "add", oldIndex, newIndex].
  function sequence(a, b) {
    let start = 0;
    while (start < a.length && start < b.length && a[start] === b[start]) start += 1;
    let endA = a.length, endB = b.length;
    while (endA > start && endB > start && a[endA - 1] === b[endB - 1]) { endA -= 1; endB -= 1; }
    const n = endA - start, m = endB - start, ops = [];
    for (let k = 0; k < start; k += 1) ops.push(["eq", k, k]);
    const width = m + 1, table = new Uint32Array((n + 1) * width);
    for (let i = n - 1; i >= 0; i -= 1) {
      for (let j = m - 1; j >= 0; j -= 1) {
        table[i * width + j] = a[start + i] === b[start + j]
          ? table[(i + 1) * width + j + 1] + 1
          : Math.max(table[(i + 1) * width + j], table[i * width + j + 1]);
      }
    }
    let i = 0, j = 0;
    while (i < n && j < m) {
      if (a[start + i] === b[start + j]) ops.push(["eq", start + i++, start + j++]);
      else if (table[(i + 1) * width + j] >= table[i * width + j + 1]) ops.push(["del", start + i++, -1]);
      else ops.push(["add", -1, start + j++]);
    }
    while (i < n) ops.push(["del", start + i++, -1]);
    while (j < m) ops.push(["add", -1, start + j++]);
    for (let k = 0; endA + k < a.length; k += 1) ops.push(["eq", endA + k, endB + k]);
    return ops;
  }


  // Punctuation and spaces between two changes join the change around them, and so does one short word (and, the, of)
  // inside a rewritten phrase, where it matches by coincidence. A longer word or a number the author kept stays
  // unmarked, and so does any word between two pure insertions or two pure deletions.
  function tidy(ops, before, after) {
    const runs = [];
    for (const op of ops) {
      const equal = op[0] === "eq";
      if (!runs.length || runs.at(-1).equal !== equal) runs.push({equal, ops: []});
      runs.at(-1).ops.push(op);
    }
    const changes = (run, type) => run.ops.some(([kind, i, j]) => kind === type && hasWord(type === "del" ? before[i] : after[j]));
    return runs.flatMap((run, position) => {
      const previous = runs[position - 1], next = runs[position + 1];
      if (!run.equal || !previous || !next) return run.ops;
      const words = run.ops.map(([, i]) => before[i]).filter(hasWord);
      const rewritten = ["del", "add"].every(type => changes(previous, type) || changes(next, type));
      const joins = !words.length || (words.length === 1 && rewritten && /^\p{L}{1,3}$/u.test(words[0]));
      return joins ? run.ops.flatMap(([, i, j]) => [["del", i, -1], ["add", -1, j]]) : run.ops;
    });
  }

  // Compare two values. The result is {mode, parts}: mode "inline" when the revision is worth marking, "whole" when
  // the values are too different to mark, "same" when no word differs; parts are {same: text} or {del, ins} in reading order.
  function compare(before, after, rule = PROPOSAL_MARKING) {
    const x = tokenize(before || ""), y = tokenize(after || "");
    if (!x.length || !y.length || x.length * y.length > 250000) return {mode: "whole", parts: []};
    const parts = [];
    let del = "", ins = "", same = "";
    for (const [type, i, j] of tidy(sequence(x, y), x, y)) {
      if (type === "eq") {
        if (del || ins) { parts.push({del, ins}); del = ins = ""; }
        same += x[i];
      } else {
        if (same) { parts.push({same}); same = ""; }
        if (type === "del") del += x[i];
        else ins += y[j];
      }
    }
    if (del || ins) parts.push({del, ins});
    if (same) parts.push({same});
    // Changes one unchanged word apart count as one stretch.
    let hunks = 0, kept = Infinity;
    for (const part of parts) {
      if ("same" in part) { kept += wordsOf(part.same).length; continue; }
      if (!hasWord(part.del) && !hasWord(part.ins)) continue;
      if (kept > 1) hunks += 1;
      kept = 0;
    }
    if (!hunks) return {mode: "same", parts};
    const sharedWords = parts.reduce((total, part) => total + ("same" in part ? wordsOf(part.same).length : 0), 0);
    const short = Math.max(wordsOf(before).length, wordsOf(after).length) <= SHORT_VALUE;
    const close = sharedWords >= SHARED_WORDS && hunks <= rule.hunks
      && (similarity(before, after) >= rule.similarity || hunks <= rule.loose);
    return {mode: short || close ? "inline" : "whole", parts};
  }

  // The author's text with its words in `ins`, and its own surrounding spaces outside the mark.
  function insertedNodes(text) {
    if (!hasWord(text)) return text ? [document.createTextNode(text)] : [];
    const [, before, words, after] = text.match(/^(\s*)([\s\S]*?)(\s*)$/);
    return [before, make("ins", words), after].filter(Boolean);
  }

  // The marked revision as nodes: unchanged words as text, deleted words in del, inserted words in ins. The one space
  // the author did not write separates a struck run from the inserted run that replaces it.
  function revisionNodes(result) {
    const nodes = [];
    for (const part of result.parts) {
      if ("same" in part) { nodes.push(part.same); continue; }
      if (!hasWord(part.del)) { nodes.push(...insertedNodes(part.ins)); continue; }
      const [, before, words, after] = part.del.match(/^(\s*)([\s\S]*?)(\s*)$/);
      nodes.push(before, make("del", words));
      if (!part.ins) nodes.push(after);
      else if (hasWord(part.ins)) nodes.push(/^\s*[,.;:!?)\]]/.test(part.ins) ? "" : " ", ...insertedNodes(part.ins.trimStart()));
      else nodes.push(part.ins);
    }
    return nodes.filter(node => node !== "");
  }

  // The user's wording as one uninterrupted sentence, exactly as written, with only the words they changed marked.
  // An edit that only removes words has nothing to mark, so it shows the removed words struck in place.
  function editNodes(proposal, wording) {
    if (!wording) return ["Nothing"];
    const result = proposal === null ? {mode: "whole"} : compare(proposal, wording, EDIT_MARKING);
    if (result.mode !== "inline") return [wording];
    if (!result.parts.some(part => hasWord(part.ins || ""))) return revisionNodes(result);
    return result.parts.flatMap(part => "same" in part ? [part.same] : insertedNodes(part.ins));
  }

  // The agent's words that a marked edit replaced, quoted in reading order; null when there are none to name. An
  // ellipsis marks a quotation that starts partway through the agent's sentence.
  function replacedWords(proposal, wording) {
    const result = proposal === null || !wording ? {mode: "whole"} : compare(proposal, wording, EDIT_MARKING);
    if (result.mode !== "inline" || !result.parts.some(part => hasWord(part.ins || ""))) return null;
    const removed = result.parts.map((part, position) => [(part.del || "").trim(), position]).filter(([words]) => hasWord(words));
    return removed.length ? removed.map(([words, position]) => `“${position ? "…" : ""}${words}”`).join(", ") : null;
  }

  let record = connection.record || {revision: 0, plans: {}};
  let edits = structuredClone(record.plans || {});
  let saving = null, queued = false, conflict = false, failed = "";
  let removal = null;                  // {plan, change, position}: the added change last removed, until the next edit
  const openDetails = new Set();       // disclosures the user opened, as "location:index:part", kept across redraws

  const textOf = (row, selector) => row.querySelector(selector)?.textContent ?? null;

  // Read the server-rendered plans once and upgrade each into the editable checklist.
  const plans = [...document.querySelectorAll(".plan-diff[data-plan]")].map((element, position) => {
    const list = element.querySelector(":scope > .plan-rows");
    const rows = [...(list?.querySelectorAll(":scope > li[data-row]") || [])].map(row => ({
      element: row,
      index: row.dataset.row,
      action: row.dataset.action,
      target: row.querySelector(".plan-target strong")?.textContent || "",
      summary: textOf(row, ".plan-row-summary"),
      scope: textOf(row, ".plan-scope"),
      owner: textOf(row, ".plan-owner"),
      current: textOf(row, ".plan-state-current dd"),
      proposed: textOf(row, ".plan-state-proposed dd"),
      effect: textOf(row, ".plan-state-effect dd"),
    }));
    const owner = textOf(element, ":scope > .plan-counts .plan-owner");
    // A plan that proposes one kind of change names it once, in its header, instead of on every row.
    const kinds = new Set(rows.map(row => row.action).filter(action => action !== "unchanged"));
    const kind = kinds.size === 1 ? [...kinds][0] : null;
    element.dataset.enhanced = "true";
    element.querySelector(":scope > .plan-counts")?.remove();
    const ledger = make("div", null, "plan-ledger");
    if (connection.editable) ledger.classList.add("plan-ledger--editable");
    const bar = make("div", null, "plan-bar");
    const footer = make("div", null, "plan-footer");
    const status = make("p", null, "plan-save-status");
    status.setAttribute("role", "status");
    list.before(ledger);
    ledger.append(bar, list, footer);
    footer.append(status);
    return {element, position, location: element.dataset.plan, owner, kind, ledger, bar, list, footer, status, rows};
  });
  if (!plans.length) return;

  let activePlan = plans.at(-1);

  // Provide a quiet footer Feedback link on narrow viewports where the floating widget is suppressed over plans.
  const mainElement = document.querySelector("main");
  if (mainElement && !mainElement.querySelector(".plan-feedback-foot")) {
    const foot = make("p", null, "plan-feedback-foot");
    const link = make("a", "Feedback", "quiet-link");
    link.href = new URL("/feedback?application=status", document.querySelector('script[data-application="status"][src$="/sdk/feedback.js"]')?.src || location.origin).href;
    link.target = "_blank";
    link.rel = "noopener";
    link.addEventListener("click", () => {
      const address = window.PersonalAppFeedback?.url?.();
      if (address) link.href = address;
    });
    foot.append(link);
    mainElement.append(foot);
  }

  const planEdit = location => (edits[location] ||= {rows: {}, added: []});
  const rowEdit = (location, index) => edits[location]?.rows?.[index] || {};
  const newIdentifier = () => Math.random().toString(36).slice(2, 10);
  const plural = (count, singular, pluralWord = singular + "s") => `${count} ${count === 1 ? singular : pluralWord}`;
  // "By Marshall", "By this agent": an owner that opens with an article reads as a phrase, not a name.
  // "By" is bound to the owner's first word with a no-break space, so a wrapped header never strands "By" at a line end.
  const byline = owner => `By\u00a0${owner.replace(/^(This|The|An?) /, article => article.toLowerCase().replace(" ", "\u00a0"))}`;

  // The response buttons of this item that carry the edits, named as its response panel names them. The edits are
  // stored with that response whether or not a conversation is linked, so the names hold either way.
  function sendingButtons() {
    const item = configuration.delivery ? {...configuration.delivery, kind: "delivery"} : configuration.item;
    if (!item || !controls.responseTarget) return "Approve, Done or Reply";
    const target = controls.responseTarget(item);
    const primary = item.asks ? (target.choices.length ? "Approve" : target.needs.length ? "Done" : null) : null;
    return primary ? `${primary} or Reply` : "Reply";
  }
  const savedCaption = `Saved · Sent with your next ${sendingButtons()}`;

  function prune() {
    for (const [location, edit] of Object.entries(edits)) {
      for (const [index, row] of Object.entries(edit.rows || {})) {
        if (!Object.keys(row).length) delete edit.rows[index];
      }
      if (!Object.keys(edit.rows || {}).length && !(edit.added || []).length) delete edits[location];
    }
  }

  // Serialize save requests one at a time; queue any concurrent edit made while a request is in flight.
  async function save(originPlan = activePlan) {
    activePlan = originPlan || plans.at(-1);
    prune();
    if (saving) { queued = true; return; }
    failed = "";
    drawStatus("Saving…");
    saving = request("/api/plan-edits", {
      kind: connection.kind, id: connection.id, revision: record.revision, plans: edits,
    });
    try {
      const result = await saving;
      record = result.record;
      connection.summary = result.summary;
      conflict = false;
    } catch (error) {
      if (error.status === 409) conflict = true;
      else failed = error.message || "Plan edits could not be saved.";
    } finally {
      saving = null;
    }
    if (queued && !conflict && !failed) { queued = false; return save(activePlan); }
    queued = false;
    drawStatus();
  }

  async function loadSaved() {
    try {
      const result = await request(`/api/plan-edits/${connection.kind}/${connection.id}`);
      record = result.record || {revision: 0, plans: {}};
      edits = structuredClone(record.plans || {});
      connection.summary = result.summary;
      conflict = false;
      failed = "";
      removal = null;
      drawAll();
    } catch (error) {
      failed = error.message;
      drawStatus();
    }
  }

  async function keepMine() {
    try {
      const result = await request(`/api/plan-edits/${connection.kind}/${connection.id}`);
      record = {...record, revision: (result.record || {}).revision || 0};
      conflict = false;
      save(activePlan);
    } catch (error) {
      failed = error.message;
      drawStatus();
    }
  }

  // The header states the outcome in words. Untouched, it reads as the proposal: "7 removals", "6 proposed changes".
  // Once the user skips, edits, notes or adds, it counts what will be carried, the user's added rows included ("5 changes
  // included"), then what the user changed ("2 skipped · 1 edited · 1 added"). The owner every row shares is at its right.
  function drawBar(plan) {
    const edit = edits[plan.location] || {};
    const rowEdits = edit.rows || {};
    const added = (edit.added || []).length;
    let proposed = 0, kept = 0, skipped = 0, unchanged = 0, edited = 0, notes = 0, oneKind = Boolean(plan.kind);
    for (const row of plan.rows) {
      const change = rowEdits[row.index] || {};
      const amended = "target" in change || "proposed" in change;
      if (row.action === "unchanged" && !amended) {
        unchanged += 1;
      } else {
        proposed += 1;
        if (change.included === false) skipped += 1;
        else kept += 1;
        if (row.action === "unchanged") oneKind = false;     // the user proposed a change to a row the agent left alone
      }
      if (amended) edited += 1;
      else if (change.note) notes += 1;
    }
    const kindNoun = oneKind ? [KINDS[plan.kind].toLowerCase(), KIND_PLURALS[plan.kind]] : null;
    const adjusted = skipped || edited || added || notes;
    const included = kept + added;
    let lead;
    if (!adjusted) {
      lead = !proposed ? "No proposed changes" : kindNoun ? plural(proposed, ...kindNoun) : plural(proposed, "proposed change");
    } else {
      const noun = kindNoun && !added ? kindNoun : ["change", "changes"];
      lead = included ? `${plural(included, ...noun)} included` : `No ${noun[1]} included`;
    }
    const detail = [
      skipped && `${skipped} skipped`,
      edited && `${edited} edited`,
      added && `${added} added`,
      notes && plural(notes, "note"),
      unchanged && `${unchanged} unchanged`,
    ].filter(Boolean);
    // One run of text: it stays on one line where it fits and otherwise wraps word by word, separators kept at line ends.
    // The owner stands at the right on wide screens. On phones it trails the run instead ("… · By Marshall"), on every plan,
    // so who proposed a plan never depends on the width of the screen.
    const outcome = make("span", null, "plan-outcome");
    outcome.append(make("span", lead, "plan-tally"), ...detail.map(part => make("span", part, "plan-tally-detail")));
    if (plan.owner) outcome.append(make("span", byline(plan.owner), "plan-by-inline"));
    plan.bar.replaceChildren(outcome);
    if (plan.owner) plan.bar.append(make("span", byline(plan.owner), "plan-by"));
  }

  // A disclosure that keeps its state across redraws: a button with aria-expanded controlling a region.
  function disclosure(key, button, region) {
    const open = openDetails.has(key);
    region.id = `plan-region-${key.replace(/[^a-z0-9]+/gi, "-")}`;
    region.hidden = !open;
    button.type = "button";
    button.setAttribute("aria-expanded", String(open));
    button.setAttribute("aria-controls", region.id);
    button.append(controls.createChevron());
    button.onclick = () => {
      const opening = region.hidden;
      region.hidden = !opening;
      button.setAttribute("aria-expanded", String(opening));
      if (opening) openDetails.add(key);
      else openDetails.delete(key);
    };
  }

  // Labelled values in one list. Each pair is a term and its value, as text or as marked nodes.
  function valueList(pairs) {
    const list = make("dl", null, "plan-states");
    for (const [label, value, kind] of pairs) {
      const pair = make("div", null, `plan-state-${kind}`);
      const definition = make("dd");
      definition.append(...[value].flat());
      pair.append(make("dt", label), definition);
      list.append(pair);
    }
    return list;
  }

  function subline(...parts) {
    const line = make("div", null, "plan-subline");
    line.append(...parts.filter(Boolean));
    return line;
  }

  function controlButton(label, name, className, handler) {
    const button = make("button", label, `quiet ${className}`);
    button.type = "button";
    button.setAttribute("aria-label", name);
    button.onclick = handler;
    return button;
  }

  // A paragraph that opens with a run-in label ("Your edit", "Agent's estimate", "Your note", "Effect"), so a label never
  // costs a line of its own.
  function labelled(label, content, className) {
    const line = make("p", null, className);
    if (label) line.append(make("span", label, "plan-label"), " ");
    line.append(...(Array.isArray(content) ? content : [content]));
    return line;
  }

  // A row reads in the order of the decision: the change's name and its checkbox, then one plain line saying what
  // changes and what it means (the agent's summary, or the user's own wording once edited), the marked revision when the
  // values are close enough to mark, the user's note, and one quiet line of facts that always ends in Details. Details
  // opens every value the row does not already show whole. A skipped row keeps only its name, note and facts line.
  function drawRow(plan, row) {
    const edit = rowEdit(plan.location, row.index);
    const included = edit.included !== false;
    const targetEdited = "target" in edit;
    const proposedEdited = "proposed" in edit;
    const amended = targetEdited || proposedEdited;
    const key = `${plan.location}:${row.index}`;
    const currentTarget = edit.target ?? row.target;
    const reference = row.action === "unchanged" && !amended;

    const element = make("li", null, "plan-row");
    element.dataset.row = row.index;
    element.dataset.action = row.action;
    element.dataset.included = String(included);
    element.dataset.edited = String(amended);
    // Every row whose words the user changed, by an edit or a note, carries the ink edge.
    element.dataset.touched = String(amended || Boolean(edit.note));

    // The decision sits in the left column: checked means the change goes ahead. Unchanged rows propose nothing to
    // include; a skip that an earlier page saved on one stays reversible.
    const check = make("div", null, "plan-check");
    if (connection.editable && (row.action !== "unchanged" || !included)) {
      const toggle = make("label", null, "plan-include");
      const checkbox = make("input");
      checkbox.type = "checkbox";
      checkbox.checked = included;
      checkbox.setAttribute("aria-label", `Include ${currentTarget}`);
      checkbox.onchange = () => {
        const next = planEdit(plan.location).rows[row.index] ||= {};
        if (checkbox.checked) delete next.included;
        else next.included = false;
        removal = null;
        redrawRow(plan, row);
        save(plan);
      };
      toggle.append(checkbox);
      check.append(toggle);
    }

    const header = make("div", null, "plan-target");
    const titleLine = make("div", null, "plan-title-line");
    titleLine.append(make("strong", currentTarget));
    if (targetEdited) titleLine.append(make("span", `Was ${row.target}`, "plan-was"));
    header.append(titleLine);
    if (connection.editable) {
      const strip = make("div", null, "plan-controls");
      strip.append(controlButton("Edit", `Edit ${currentTarget}`, "plan-edit", () => openRowForm(plan, row)));
      header.append(strip);
    }

    // What the row says without a tap. `shown` records the values already read whole, so Details does not repeat them.
    const lines = [];
    const shown = new Set();
    const wording = proposedEdited ? editNodes(row.proposed, edit.proposed) : null;
    if (!included) {
      // The user has decided: everything but the note waits in Details.
    } else if (proposedEdited) {
      // The user's words are what will be carried out, then the agent's words they replaced. The effect describes the
      // agent's own version, so it waits in Details as the agent's estimate.
      lines.push(labelled("Your edit", wording, "plan-lead"));
      shown.add("wording");
      const replaced = replacedWords(row.proposed, edit.proposed);
      if (replaced) lines.push(labelled("Agent wrote", replaced, "plan-effect"));
    } else if (row.summary !== null) {
      lines.push(make("p", row.summary, "plan-lead"));
      shown.add("summary");
      if (!reference && row.current !== null && row.proposed !== null) {
        const result = compare(row.current, row.proposed);
        if (result.mode === "inline") lines.push(labelled(null, revisionNodes(result), "plan-revision"));
      }
    } else {
      // A plan written before summaries leads with the agent's own words: the marked revision when the values are close,
      // otherwise the proposed state (the current state for a removal or an unchanged row), then the effect.
      const result = !reference && row.current !== null && row.proposed !== null ? compare(row.current, row.proposed) : {mode: "whole"};
      if (result.mode === "inline") {
        lines.push(labelled(null, revisionNodes(result), "plan-lead"));
      } else if (row.proposed !== null && !reference) {
        lines.push(make("p", row.proposed, "plan-lead"));
        shown.add("proposed");
      } else if (row.current !== null) {
        // Without the label, what a removed thing does today reads as what will happen.
        lines.push(labelled(row.action === "remove" ? "Removes" : null, row.current, "plan-lead"));
        shown.add("current");
      }
      if (row.effect !== null && !reference) {
        lines.push(labelled("Effect", row.effect, "plan-effect"));
        shown.add("effect");
      }
    }
    if (edit.note) lines.push(labelled("Your note", edit.note, "plan-note"));

    const pairs = [
      ["wording", "Your edit", wording],
      !proposedEdited && ["summary", "Summary", row.summary],
      ["current", "Now", row.current],
      ["proposed", proposedEdited ? "Agent's version" : "Proposed", row.proposed],
      proposedEdited && ["summary", "Agent's summary", row.summary],
      ["effect", proposedEdited ? "Agent's estimate" : "Effect", row.effect],
    ].filter(Boolean).filter(([name, , value]) => value !== null && !shown.has(name)).map(([name, label, value]) => [label, value, name]);
    let details = null, detailsToggle = null;
    if (pairs.length) {
      detailsToggle = make("button", "Details", "quiet plan-details-toggle");
      details = make("div", null, "plan-details");
      details.append(valueList(pairs));
      disclosure(`${key}:details`, detailsToggle, details);
    }
    const facts = subline(
      (!plan.kind || row.action === "unchanged") && make("span", KINDS[row.action] || row.action, "plan-action"),
      row.scope !== null && make("span", row.scope, "plan-context"),
      row.owner !== null && make("span", row.owner, "plan-context"),
      amended && make("span", "Edited", "plan-mark plan-mark--edited"),
      !included && make("span", "Skipped", "plan-mark plan-mark--skipped"),
      detailsToggle,
    );

    const body = make("div", null, "plan-body");
    body.append(header, ...lines);
    if (facts.childElementCount) body.append(facts);
    if (details) body.append(details);
    element.append(check, body);
    row.element.replaceWith(element);
    row.element = element;
  }

  function buildAddedRow(plan, change) {
    const element = make("li", null, "plan-row plan-row--yours");
    element.dataset.included = "true";
    element.dataset.edited = "true";
    element.dataset.touched = "true";
    element.dataset.added = change.id;

    const header = make("div", null, "plan-target");
    const titleLine = make("div", null, "plan-title-line");
    titleLine.append(make("strong", change.target));
    header.append(titleLine);

    if (connection.editable) {
      const strip = make("div", null, "plan-controls");
      // One tap removes a change the user added; Undo in the footer brings it back.
      const removeButton = controlButton("Remove", `Remove ${change.target}`, "plan-remove", () => {
        const edit = planEdit(plan.location);
        const position = edit.added.findIndex(entry => entry.id === change.id);
        if (position < 0) return;
        edit.added.splice(position, 1);
        removal = {plan, change, position};
        drawPlan(plan);
        drawStatus();
        plan.footer.querySelector(".plan-add")?.focus();
        save(plan);
      });
      const editButton = controlButton("Edit", `Edit ${change.target}`, "plan-edit", () => openAddedForm(plan, element, change));
      strip.append(removeButton, editButton);
      header.append(strip);
    }

    const body = make("div", null, "plan-body");
    body.append(header);
    if (change.proposed) body.append(make("p", change.proposed, "plan-lead"));
    if (change.note) body.append(labelled("Your note", change.note, "plan-note"));
    body.append(subline(make("span", "Added by you", "plan-mark plan-mark--yours")));
    element.append(make("div", null, "plan-check"), body);
    return element;
  }

  function unchangedInsertionAnchor(plan) {
    return [...plan.list.querySelectorAll(":scope > li[data-row]")]
      .find(item => item.dataset.action === "unchanged" && item.dataset.edited !== "true") || null;
  }

  function drawPlan(plan) {
    for (const row of plan.rows) drawRow(plan, row);
    plan.list.querySelectorAll(":scope > .plan-row--yours, :scope > .plan-row--form").forEach(node => node.remove());
    const anchor = unchangedInsertionAnchor(plan);
    for (const change of edits[plan.location]?.added || []) {
      const node = buildAddedRow(plan, change);
      if (anchor) plan.list.insertBefore(node, anchor);
      else plan.list.append(node);
    }
    plan.footer.querySelector(":scope > .plan-add")?.remove();
    if (connection.editable) {
      const addButton = make("button", "Add a change", "quiet plan-add");
      addButton.type = "button";
      const plus = make("span", "+ ");
      plus.setAttribute("aria-hidden", "true");
      addButton.prepend(plus);
      addButton.onclick = () => openAddedForm(plan, null, null);
      plan.footer.prepend(addButton);
    }
    drawBar(plan);
  }

  function redrawRow(plan, row) {
    const focused = document.activeElement?.closest?.(".plan-row") === row.element;
    drawPlan(plan);
    if (focused) (row.element.querySelector("input[type=checkbox]") || row.element.querySelector(".plan-edit"))?.focus();
  }

  function drawStatus(working = "") {
    for (const plan of plans) {
      const statusNode = plan.status;
      statusNode.replaceChildren();
      statusNode.classList.remove("tone-critical");
      const planHasEdits = Boolean(edits[plan.location]);
      const isTarget = plan === activePlan;

      if (!connection.editable) {
        statusNode.hidden = !planHasEdits;
        plan.footer.hidden = !planHasEdits;
        if (planHasEdits) {
          statusNode.textContent = record.saved_at
            ? `Saved ${controls.time(record.saved_at)}`
            : "Saved amendments";
        }
        continue;
      }

      plan.footer.hidden = false;
      if (isTarget && conflict) {
        statusNode.hidden = false;
        statusNode.append(make("span", "Changed in another tab. "));
        const loadButton = make("button", "Load latest", "quiet");
        const keepButton = make("button", "Keep mine", "quiet");
        loadButton.type = keepButton.type = "button";
        loadButton.onclick = loadSaved;
        keepButton.onclick = keepMine;
        statusNode.append(loadButton, keepButton);
        continue;
      }
      if (isTarget && failed) {
        // The edits stay on the page; Try again sends them once more.
        statusNode.hidden = false;
        statusNode.classList.add("tone-critical");
        const words = make("span", "Not saved ·");
        words.title = failed;
        const retryButton = make("button", "Try again", "quiet");
        retryButton.type = "button";
        retryButton.onclick = () => save(plan);
        statusNode.append(words, retryButton);
        continue;
      }
      if (isTarget && working) {
        statusNode.hidden = false;
        statusNode.textContent = working;
        continue;
      }
      if (removal?.plan === plan) {
        statusNode.hidden = false;
        statusNode.append(make("span", `Removed “${removal.change.target}” ·`));
        const undoButton = make("button", "Undo", "quiet plan-undo");
        undoButton.type = "button";
        undoButton.onclick = () => {
          const {change, position} = removal;
          const edit = planEdit(plan.location);
          edit.added.splice(Math.min(position, edit.added.length), 0, change);
          removal = null;
          drawPlan(plan);
          drawStatus();
          plan.list.querySelector(`[data-added="${change.id}"] .plan-edit`)?.focus();
          save(plan);
        };
        statusNode.append(undoButton);
        continue;
      }
      statusNode.hidden = !planHasEdits;
      statusNode.textContent = planHasEdits ? savedCaption : "";
    }
  }

  function drawAll() {
    for (const plan of plans) drawPlan(plan);
    drawStatus();
  }

  // ---- Inline Forms
  function autoSizeTextarea(textarea) {
    if (CSS.supports("field-sizing", "content")) return;
    const fit = () => {
      textarea.style.height = "auto";
      const border = textarea.offsetHeight - textarea.clientHeight;
      textarea.style.height = `${textarea.scrollHeight + border}px`;
    };
    textarea.addEventListener("input", fit);
    requestAnimationFrame(fit);
  }

  // Every field wraps its text, so a long target is read whole on a phone instead of scrolling inside one line. A
  // single-line field (a target) takes no line breaks: Enter submits, as it would in a text input.
  function createField(label, value, {multiline = false, required = false, placeholder = ""} = {}) {
    const wrapper = make("label", null, "plan-field");
    wrapper.append(make("span", label, "plan-field-label"));
    const input = make("textarea");
    input.value = value || "";
    input.placeholder = placeholder;
    input.required = required;
    input.maxLength = multiline ? 1000 : 200;
    input.rows = 1;
    autoSizeTextarea(input);
    if (!multiline) {
      input.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.isComposing) {
          event.preventDefault();
          input.form?.requestSubmit();
        }
      });
      input.addEventListener("input", () => {
        if (/[\r\n]/.test(input.value)) input.value = input.value.replace(/\s*[\r\n]+\s*/g, " ");
      });
    }
    wrapper.append(input);
    return {wrapper, input};
  }

  function createForm({heading, metaNodes = [], referencePairs = [], fields, buttons, onCancel}) {
    const element = make("form", null, "plan-form");
    element.noValidate = true;

    const head = make("div", null, "plan-form-head");
    head.append(make("p", heading, "plan-form-heading"));
    if (metaNodes.length) {
      const meta = make("div", null, "plan-subline");
      meta.append(...metaNodes);
      head.append(meta);
    }
    element.append(head);

    if (referencePairs.length) {
      const reference = make("dl", null, "plan-form-reference");
      if (referencePairs.length === 2 && referencePairs.every(([, value]) => value.length <= PAIRED_LIMIT)) {
        reference.classList.add("plan-form-reference--paired");
      }
      for (const [term, definition] of referencePairs) {
        const cell = make("div");
        cell.append(make("dt", term), make("dd", definition));
        reference.append(cell);
      }
      element.append(reference);
    }

    const fieldGroup = make("div", null, "plan-form-fields");
    fieldGroup.append(...fields.map(entry => entry.wrapper));
    element.append(fieldGroup);

    const strip = make("div", null, "plan-form-buttons");
    for (const {label, className, submit = false, handler = null} of buttons) {
      const button = make("button", label, className);
      button.type = submit ? "submit" : "button";
      if (!submit && handler) button.onclick = handler;
      strip.append(button);
    }
    element.append(strip);
    element.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCancel();
      }
    });
    return element;
  }

  function openRowForm(plan, row) {
    const edit = rowEdit(plan.location, row.index);
    const target = createField("Target", edit.target ?? row.target, {required: true});
    const fields = [target];
    const proposed = row.action === "remove" ? null : createField(
      row.action === "unchanged" ? "Proposed (optional)" : "Proposed",
      edit.proposed ?? row.proposed ?? "",
      {multiline: true},
    );
    if (proposed) fields.push(proposed);
    const note = createField("Note for the agent", edit.note, {multiline: true, placeholder: "Optional"});
    fields.push(note);

    const metaNodes = [make("span", KINDS[row.action] || row.action, "plan-action")];
    if (row.scope !== null) metaNodes.push(make("span", row.scope, "plan-context"));

    // The field already holds the agent's proposal until the user changes it; only then is it repeated for reference.
    const referencePairs = [];
    if (row.current !== null) referencePairs.push(["Now", row.current]);
    // The agent's proposal stays in view as a reference while the person rewrites the Proposed field below it.
    if (row.proposed !== null) referencePairs.push(["Agent's version", row.proposed]);

    const close = () => {
      drawPlan(plan);
      drawStatus();
      row.element.querySelector(".plan-edit")?.focus();
    };

    const buttons = [
      {label: "Done", className: "primary", submit: true},
      {label: "Cancel", className: "quiet", handler: close},
    ];
    if (Object.keys(edit).some(key => key !== "included")) {
      buttons.push({
        label: "Use agent's version",
        className: "quiet plan-restore",
        handler: () => {
          const next = planEdit(plan.location).rows[row.index] || {};
          delete next.target;
          delete next.proposed;
          delete next.note;
          removal = null;
          close();
          save(plan);
        },
      });
    }

    const formElement = createForm({
      heading: row.action === "unchanged" ? "Propose a change" : "Edit change",
      metaNodes,
      referencePairs,
      fields,
      buttons,
      onCancel: close,
    });

    // As the user rewrites the proposal, the agent's version above the field marks the user's changes in place, the way a
    // suggested change is previewed, wherever the two are close enough to mark.
    const agentCell = proposed && row.proposed !== null ? [...formElement.querySelectorAll(".plan-form-reference > div")].at(-1) : null;
    if (agentCell) {
      const [term, definition] = agentCell.children;
      const markChanges = () => {
        const typed = proposed.input.value.trim();
        const result = typed && typed !== row.proposed ? compare(row.proposed, typed, EDIT_MARKING) : {mode: "same"};
        if (result.mode === "inline") {
          term.textContent = "Agent's version, with your changes";
          definition.replaceChildren(...revisionNodes(result));
        } else {
          term.textContent = "Agent's version";
          definition.textContent = row.proposed;
        }
      };
      proposed.input.addEventListener("input", markChanges);
      markChanges();
    }

    target.input.addEventListener("input", () => target.input.setCustomValidity(""));
    formElement.onsubmit = event => {
      event.preventDefault();
      const value = target.input.value.replace(/\s+/g, " ").trim();
      if (!value) {
        target.input.setCustomValidity("Enter what changes.");
        target.input.reportValidity();
        return;
      }
      const next = planEdit(plan.location).rows[row.index] ||= {};
      if (value !== row.target) next.target = value;
      else delete next.target;
      if (proposed) {
        const text = proposed.input.value.trim();
        if (text !== (row.proposed || "")) next.proposed = text;
        else delete next.proposed;
      }
      const words = note.input.value.trim();
      if (words) next.note = words;
      else delete next.note;
      removal = null;
      close();
      save(plan);
    };

    row.element.dataset.editing = "true";
    row.element.replaceChildren(formElement);
    (proposed || target).input.focus();
  }

  function openAddedForm(plan, existingElement, change) {
    plan.list.querySelectorAll(":scope > .plan-row--form").forEach(node => node.remove());
    const target = createField("Target", change?.target, {required: true, placeholder: "What changes"});
    const proposed = createField("Proposed", change?.proposed, {multiline: true, required: true, placeholder: "New value or rule"});
    const note = createField("Note for the agent", change?.note, {multiline: true, placeholder: "Optional"});
    const holder = existingElement || make("li", null, "plan-row plan-row--form");

    const close = () => {
      drawPlan(plan);
      drawStatus();
      (change
        ? plan.list.querySelector(`[data-added="${change.id}"] .plan-edit`)
        : plan.footer.querySelector(".plan-add"))?.focus();
    };

    const formElement = createForm({
      heading: change ? "Edit your change" : "Add a change",
      fields: [target, proposed, note],
      buttons: [
        {label: change ? "Done" : "Add", className: "primary", submit: true},
        {label: "Cancel", className: "quiet", handler: close},
      ],
      onCancel: close,
    });

    // Nothing is saved until Add, and Add waits until the change has a target and a proposed state.
    const commitButton = formElement.querySelector("button[type=submit]");
    const complete = () => Boolean(target.input.value.trim() && proposed.input.value.trim());
    const sync = () => { commitButton.disabled = !complete(); };
    target.input.addEventListener("input", sync);
    proposed.input.addEventListener("input", sync);
    sync();

    formElement.onsubmit = event => {
      event.preventDefault();
      if (!complete()) return;
      const entry = {id: change?.id || newIdentifier(), target: target.input.value.trim(), proposed: proposed.input.value.trim()};
      if (note.input.value.trim()) entry.note = note.input.value.trim();
      const edit = planEdit(plan.location);
      edit.added = change
        ? edit.added.map(existing => existing.id === change.id ? entry : existing)
        : [...edit.added, entry];
      removal = null;
      drawPlan(plan);
      drawStatus();
      plan.list.querySelector(`[data-added="${entry.id}"] .plan-edit`)?.focus();
      save(plan);
    };

    if (existingElement) {
      existingElement.dataset.editing = "true";
      existingElement.replaceChildren(formElement);
    } else {
      holder.append(formElement);
      const anchor = unchangedInsertionAnchor(plan);
      if (anchor) plan.list.insertBefore(holder, anchor);
      else plan.list.append(holder);
      const addButton = plan.footer.querySelector(":scope > .plan-add");
      if (addButton) addButton.hidden = true;
    }
    target.input.focus();
  }

  window.StatusPlanEdits = {summary: () => connection.summary || [], compare, revisionNodes, editNodes, replacedWords, EDIT_MARKING, PROPOSAL_MARKING};
  drawAll();
})();
