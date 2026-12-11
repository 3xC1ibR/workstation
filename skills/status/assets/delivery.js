"use strict";
(() => {
  const {make, request, measure, localizeTimes, RECOMMENDED, mountItemResponse} = window.StatusControls;
  const configuration = JSON.parse(document.getElementById("status-configuration").textContent);
  localizeTimes();
  for (const button of document.querySelectorAll(".copy-path")) button.onclick = async () => {
    try { await navigator.clipboard.writeText(button.dataset.path); button.textContent = "Copied"; }
    catch { button.textContent = "Select the path to copy"; }
  };
  const history = document.querySelector(".version-history");
  document.addEventListener("click", event => { if (history?.open && !history.contains(event.target)) history.open = false; });
  document.addEventListener("keydown", event => { if (event.key === "Escape" && history?.open) { history.open = false; history.querySelector("summary").focus(); } });
  if (!configuration.delivery) return;
  window.StatusReading?.show("delivery", configuration.delivery.id);

  // `delivery` is the version this page shows. A response belongs to the whole delivery and names the version it was given on.
  let delivery = {...configuration.delivery, kind: "delivery"};
  const options = delivery.decision?.options || [];
  const proposalMount = document.getElementById("delivery-proposal");
  let proposal = null, proposalReady = false, proposalTimer = null;
  const CONFIRM_DELAY = 600;             // a proposal that has just appeared cannot be confirmed by a click already under way

  // The recommendation is the first choice while the delivery is open, so the page says it once.
  function showRecommendation() {
    const recommendation = document.querySelector(".recommendation");
    const response = delivery.response;
    const approvedIt = response?.type === "accepted" && response.choice === RECOMMENDED && response.version === delivery.id;
    if (recommendation) recommendation.hidden = Boolean(delivery.latest && delivery.recommended_default && (delivery.place === "needs_response" || approvedIt));
    const earlier = document.querySelector(".response-version");
    const given = response && response.version !== delivery.id
      ? `You responded to ${delivery.response_version_number ? `version ${delivery.response_version_number}` : "an earlier version"}; this is version ${delivery.number}.` : "";
    if (earlier) { earlier.textContent = given; earlier.hidden = !given; }
  }
  const response = mountItemResponse(document.getElementById("delivery-response"), {
    item: delivery, stated: true,
    changed: next => { delivery = next; proposal = null; showRecommendation(); drawProposal(); },
  });
  showRecommendation();

  // The embedded document may propose a response. It is shown here, in the page's own words, and recorded only by Confirm.
  function propose({action, choice, note}) {
    if (!delivery.latest || delivery.place !== "needs_response") return false;
    if (action === "accept") {
      choice = choice === undefined ? RECOMMENDED : choice;
      if (choice === RECOMMENDED ? !delivery.recommended_default : !options.includes(choice)) return false;
    } else if (choice !== undefined) return false;
    const next = {action, choice: action === "accept" ? choice : undefined, note: typeof note === "string" && note.trim() ? note.trim() : undefined};
    if (proposal && JSON.stringify(proposal) === JSON.stringify(next)) return false;
    proposal = next; proposalReady = false;
    clearTimeout(proposalTimer);
    proposalTimer = setTimeout(() => { proposalReady = true; drawProposal(); }, CONFIRM_DELAY);
    drawProposal();
    return true;
  }
  window.StatusDelivery = {propose};

  function drawProposal() {
    if (!proposalMount) return;
    if (!proposal) { proposalMount.replaceChildren(); return; }
    const block = make("div", null, "response-proposal"), buttons = make("div", null, "response-buttons");
    const what = proposal.action === "dismiss" ? "close this delivery as not wanted"
      : proposal.choice === RECOMMENDED ? "approve the recommendation" : `approve “${proposal.choice}”`;
    block.append(make("p", `The document proposes: ${what}.`));
    if (proposal.note) block.append(make("p", "With the note: " + proposal.note, "note text"));
    const confirm = make("button", "Confirm"), ignore = make("button", "Ignore", "quiet");
    confirm.type = ignore.type = "button"; confirm.disabled = !proposalReady;
    confirm.onclick = () => {
      const {action, choice, note} = proposal;
      response.respond(action, action === "dismiss" ? {reason: "unwanted", note} : {choice, note});
    };
    ignore.onclick = () => { proposal = null; drawProposal(); };
    buttons.append(confirm, ignore);
    block.append(buttons);
    proposalMount.replaceChildren(block);
  }

  // Opening the page is reading it: the service records the version read and returns the delivery as it now stands.
  request("/api/delivery-response", {id: delivery.id, action: "read"}).then(next => { if (!response.writing()) response.update(next); }).catch(() => {});
  measure({type: "item_open", view: "delivery", item_kind: "delivery", item: delivery.id});
})();
