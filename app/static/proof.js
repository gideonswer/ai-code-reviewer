// Renders a diff with review notes attached to the lines they refer to.
(function () {
  "use strict";

  const LABEL = { critical: "Critical", warning: "Warning", info: "Note" };
  const RANK = { critical: 0, warning: 1, info: 2 };

  function escapeHtml(text) {
    return String(text)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  // Just enough Markdown for review comments: inline code and bold.
  function inline(text) {
    return escapeHtml(text)
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  }

  function el(tag, className, html) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (html !== undefined) node.innerHTML = html;
    return node;
  }

  function noteNode(f, index) {
    const note = el("div", "note " + f.severity);
    note.style.setProperty("--i", index);
    note.appendChild(el("p", "note-title",
      '<span class="sev">' + LABEL[f.severity] + "</span>" + escapeHtml(f.title)));
    if (f.body) note.appendChild(el("p", "note-body", inline(f.body)));
    if (f.suggestion) {
      const pre = el("pre");
      pre.appendChild(el("code", null, escapeHtml(f.suggestion)));
      note.appendChild(pre);
    }
    const origin = f.rule_id ? "rule " + f.rule_id : "model review";
    note.appendChild(el("p", "note-foot", escapeHtml(f.category + ", " + origin)));
    return note;
  }

  function render(container, files, findings, options) {
    options = options || {};
    container.textContent = "";
    container.classList.remove("laid");
    if (options.marginal) container.classList.add("marginal");

    const byLine = new Map();
    (findings || []).forEach(function (f) {
      const key = f.path + ":" + f.line;
      if (!byLine.has(key)) byLine.set(key, []);
      byLine.get(key).push(f);
    });

    let order = 0;
    files.forEach(function (file) {
      const block = el("section", "proof-file");
      if (options.fileHeaders !== false) {
        const head = el("div", "proof-file-head");
        head.appendChild(el("span", "path", escapeHtml(file.path)));
        head.appendChild(el("span", "adds", "+" + file.additions));
        head.appendChild(el("span", "dels", "-" + file.deletions));
        block.appendChild(head);
      }
      file.hunks.forEach(function (hunk) {
        block.appendChild(el("div", "hunk-head", escapeHtml(hunk.header)));
        hunk.lines.forEach(function (line) {
          const kind = line.kind === "+" ? "add" : line.kind === "-" ? "del" : "ctx";
          const row = el("div", "row " + kind);
          row.appendChild(el("span", "num", line.new_no || ""));
          row.appendChild(el("span", "sign", line.kind === " " ? "" : escapeHtml(line.kind)));
          row.appendChild(el("span", "code", escapeHtml(line.text)));
          const notes = line.new_no ? byLine.get(file.path + ":" + line.new_no) : null;
          if (notes && line.kind !== "-") {
            notes.sort(function (a, b) { return RANK[a.severity] - RANK[b.severity]; });
            row.classList.add("flagged", "has-note", notes[0].severity);
            row.style.setProperty("--i", order);
            const wrap = el("div", "notes");
            wrap.dataset.severity = notes[0].severity;
            notes.forEach(function (f) { wrap.appendChild(noteNode(f, order++)); });
            row.appendChild(wrap);
          }
          block.appendChild(row);
        });
      });
      container.appendChild(block);
    });
  }

  // Move notes out of the flow and into the margin, avoiding overlaps.
  function layMargin(container) {
    container.classList.add("laid");
    container.querySelectorAll(".proof-file").forEach(function (file) {
      const layer = el("div", "margin-layer");
      file.appendChild(layer);
      let bottom = 0;
      file.querySelectorAll(".row.has-note").forEach(function (row) {
        const notes = row.querySelector(".notes");
        layer.appendChild(notes);
        const rowTop = row.offsetTop;
        const top = Math.max(rowTop, bottom + 10);
        notes.style.top = top + "px";
        const lead = el("span", "lead " + notes.dataset.severity + (top === rowTop ? " straight" : ""));
        lead.style.top = rowTop + 11 + "px";
        lead.style.height = Math.max(0, top - rowTop) + 14 + "px";
        if (top !== rowTop) lead.style.width = "0.5rem";
        layer.appendChild(lead);
        bottom = top + notes.offsetHeight;
      });
      file.style.minHeight = bottom + 16 + "px";
    });
  }

  const wide = window.matchMedia("(min-width: 1100px)");
  const marginal = [];

  function renderMarginal(container, files, findings, options) {
    render(container, files, findings, options);
    if (wide.matches) layMargin(container);
  }

  function show(container, files, findings, options) {
    options = options || {};
    if (!options.marginal) return render(container, files, findings, options);
    marginal.push([container, files, findings, options]);
    renderMarginal(container, files, findings, options);
  }

  function relayout() {
    marginal.forEach(function (args) {
      args[0].removeAttribute("data-animate");
      renderMarginal.apply(null, args);
    });
  }
  wide.addEventListener("change", relayout);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(function () {
    marginal.forEach(function (args) { if (wide.matches) { args[0].classList.remove("laid"); renderMarginal.apply(null, args); } });
  });

  window.MarginProof = { render: show, escapeHtml: escapeHtml, inline: inline, LABEL: LABEL };
})();
