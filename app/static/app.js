(function () {
  "use strict";

  // Relative timestamps in the reviews ledger
  const rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
  document.querySelectorAll("time[data-relative]").forEach(function (node) {
    const then = new Date(node.getAttribute("datetime"));
    if (isNaN(then)) return;
    const seconds = Math.round((then - Date.now()) / 1000);
    const steps = [[60, "second"], [60, "minute"], [24, "hour"], [7, "day"], [4.35, "week"], [12, "month"], [Infinity, "year"]];
    let value = seconds;
    for (const [size, unit] of steps) {
      if (Math.abs(value) < size) { node.textContent = rtf.format(Math.round(value), unit); break; }
      value /= size;
    }
    node.title = then.toLocaleString();
  });

  if (!window.MarginProof) return;
  const { render, escapeHtml } = window.MarginProof;

  // Hero example
  const heroData = document.getElementById("hero-data");
  const heroProof = document.getElementById("hero-proof");
  if (heroData && heroProof) {
    const data = JSON.parse(heroData.textContent);
    render(heroProof, data.files, data.findings, { marginal: true, fileHeaders: false });
  }

  // Playground
  const form = document.getElementById("playground-form");
  if (!form) return;
  const input = document.getElementById("diff-input");
  const button = document.getElementById("review-button");
  const status = document.getElementById("playground-status");
  const result = document.getElementById("playground-result");
  const example = document.getElementById("example-diff");

  document.getElementById("load-example").addEventListener("click", function () {
    input.value = example ? JSON.parse(example.textContent) : "";
    input.focus();
    input.setSelectionRange(0, 0);
    input.scrollTop = 0;
  });

  function setStatus(text, isError) {
    status.textContent = text;
    status.classList.toggle("error", Boolean(isError));
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const diff = input.value.trim();
    if (!diff) {
      setStatus("Paste a diff or some code first.", true);
      input.focus();
      return;
    }
    button.disabled = true;
    button.textContent = "Reviewing";
    setStatus("Reading the changes. This usually takes 5 to 20 seconds.");

    try {
      const response = await fetch("/api/review", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ diff: diff }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || (data.detail && data.detail[0] && data.detail[0].msg) || "Review failed.");
      showResult(data);
      const n = data.findings.length;
      setStatus("Reviewed " + data.files_reviewed + " file" + (data.files_reviewed === 1 ? "" : "s") +
        " in " + (data.duration_ms / 1000).toFixed(1) + " s, " + n + " finding" + (n === 1 ? "" : "s") + ".");
    } catch (error) {
      setStatus(error.message, true);
    } finally {
      button.disabled = false;
      button.textContent = "Review changes";
    }
  });

  function showResult(data) {
    const c = data.counts;
    const notes = (data.notes || []).map(function (n) { return '<p class="note-line">' + escapeHtml(n) + "</p>"; }).join("");
    const engine = data.model ? "Reviewed with " + escapeHtml(data.model) + " and pattern rules." : "Pattern rules only.";
    result.innerHTML =
      '<div class="result-summary">' +
        '<div><p class="summary-text">' + escapeHtml(data.summary) + "</p>" + notes +
        '<p class="engine-line">' + engine + "</p></div>" +
        '<dl class="figures">' +
          '<div><dt>Critical</dt><dd class="critical">' + c.critical + "</dd></div>" +
          '<div><dt>Warnings</dt><dd class="warning">' + c.warning + "</dd></div>" +
          '<div><dt>Notes</dt><dd class="info">' + c.info + "</dd></div>" +
        "</dl>" +
      "</div>" +
      '<div class="sheet"><div class="proof" id="result-proof"></div></div>';
    result.hidden = false;
    render(document.getElementById("result-proof"), data.files, data.findings, { marginal: true });
    result.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth", block: "start" });
  }
})();
