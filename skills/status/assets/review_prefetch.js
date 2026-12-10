// Start reading the review list while the page's styles and scripts load. review.js takes this answer for its
// first render and reads the list itself from then on; a failed early read leaves review.js to read and report.
(() => {
  const base = document.documentElement.dataset.base || "";
  window.StatusReviewPrefetch = fetch(base + "/api/review", {cache: "no-store"})
    .then(response => response.ok ? response.json() : null)
    .catch(() => null);
})();
