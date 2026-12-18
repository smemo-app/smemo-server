/* Admin-Logansicht: filterbare Logdatei (/api/system/logs). */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("log-filter");
  const entriesBox = document.getElementById("log-entries");
  const infoLine = document.getElementById("log-info");
  const fileSelect = document.getElementById("log-file");
  const autoBox = document.getElementById("log-autorefresh");
  let timer = null;
  let loading = false;

  function levelClass(level) {
    if (level === "ERROR" || level === "CRITICAL") return "badge badge-error";
    if (level === "WARNING") return "badge badge-warn";
    return "badge";
  }

  function renderFiles(files, selected) {
    const previous = selected || fileSelect.value;
    fileSelect.replaceChildren(S.el("option", { value: "", text: S.t("logs.all_files") }));
    (files || []).forEach(function (file) {
      const kilobytes = typeof file.size === "number" ? " · " + Math.max(1, Math.round(file.size / 1024)) + " KB" : "";
      fileSelect.appendChild(S.el("option", {
        value: file.name,
        text: file.name + kilobytes,
      }));
    });
    if (previous) fileSelect.value = previous;
  }

  function renderEntries(data) {
    const entries = data.entries || [];
    entriesBox.replaceChildren();
    if (!entries.length) {
      entriesBox.appendChild(S.el("p", { class: "muted", text: S.t("logs.no_entries") }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("logs.time") }),
      S.el("th", { text: S.t("logs.level") }),
      S.el("th", { text: S.t("logs.logger") }),
      S.el("th", { text: S.t("logs.message") })
    )));
    const body = S.el("tbody");
    entries.forEach(function (entry) {
      body.appendChild(S.el("tr", {},
        S.el("td", { class: "log-time", text: entry.at || "–" }),
        S.el("td", {}, S.el("span", {
          class: levelClass(entry.level),
          text: entry.level || "?",
        })),
        S.el("td", { class: "log-logger" }, S.el("code", { text: entry.logger || "–" })),
        S.el("td", {}, S.el("pre", { class: "log-message", text: entry.message || "" }))
      ));
    });
    table.appendChild(body);
    entriesBox.appendChild(table);
  }

  function renderInfo(data) {
    const parts = [];
    parts.push((data.entries || []).length + " " + S.t("logs.entries"));
    if (typeof data.scanned === "number" && data.scanned > (data.entries || []).length) {
      parts.push(data.scanned + " " + S.t("logs.scanned"));
    }
    if (data.truncated) parts.push(S.t("logs.truncated"));
    parts.push(S.t("logs.path") + ": " + (data.log_path || "–"));
    if (data.log_enabled === false) {
      parts.push(S.t("logs.disabled"));
    }
    infoLine.textContent = parts.join(" · ");
  }

  async function load() {
    if (loading) return;
    loading = true;
    const params = new URLSearchParams({
      level: document.getElementById("log-level").value,
      q: document.getElementById("log-query").value.trim(),
      logger: document.getElementById("log-logger").value.trim(),
      file: fileSelect.value,
      minutes: document.getElementById("log-minutes").value,
      limit: document.getElementById("log-limit").value,
    });
    try {
      const data = await S.api("/api/system/logs?" + params.toString());
      renderFiles(data.files, data.file);
      renderEntries(data);
      renderInfo(data);
    } catch (error) {
      infoLine.textContent = "";
      entriesBox.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    } finally {
      loading = false;
    }
  }

  function applyAutoRefresh() {
    if (timer) {
      window.clearInterval(timer);
      timer = null;
    }
    if (autoBox.checked) timer = window.setInterval(load, 5000);
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    load();
  });
  document.getElementById("log-refresh").addEventListener("click", load);
  fileSelect.addEventListener("change", load);
  ["log-level", "log-minutes", "log-limit"].forEach(function (id) {
    document.getElementById(id).addEventListener("change", load);
  });
  document.getElementById("log-reset").addEventListener("click", function () {
    form.reset();
    fileSelect.value = "";
    load();
  });
  autoBox.addEventListener("change", applyAutoRefresh);

  load();
})();
