/* Betriebs-Dashboard (Plan 08) inkl. Admin-Warteschlange. */
(function () {
  "use strict";
  const S = window.Smemo;
  const cards = document.getElementById("dash-cards");
  const queueBox = document.getElementById("dash-queue");
  const queueInfo = document.getElementById("dash-queue-info");
  const storageBox = document.getElementById("dash-storage");
  const modelsBox = document.getElementById("dash-models");
  const eventsBox = document.getElementById("dash-events");
  const hardwareBox = document.getElementById("dash-hardware");
  const hardwareInfo = document.getElementById("dash-hardware-info");
  const refresh = document.getElementById("dash-refresh");
  if (!cards) return;
  let timer = null;
  let queueLoading = false;

  function fmtBytes(value) {
    let size = Number(value || 0);
    const units = ["B", "kB", "MB", "GB", "TB"];
    let index = 0;
    while (size >= 1024 && index < units.length - 1) { size /= 1024; index += 1; }
    return size.toFixed(index ? 1 : 0) + " " + units[index];
  }

  function card(title, value) {
    return S.el("div", { class: "status-card" },
      S.el("strong", { text: title }), S.el("span", { text: String(value) }));
  }

  function render(data) {
    const sessions = data.sessions || {};
    cards.replaceChildren(
      card(S.t("nav.recordings"), sessions.total || 0),
      card(S.t("dashboard.today"), sessions.today || 0),
      card(S.t("dashboard.total_duration"), S.formatDuration(sessions.duration_ms || 0)),
      card(S.t("dashboard.analyses"), data.analyses || 0),
      card(S.t("dashboard.chats"), data.chats || 0),
      card(S.t("dashboard.active_captures"), data.active_captures || 0)
    );

    storageBox.replaceChildren();
    const st = S.el("table");
    st.appendChild(S.el("thead", {}, S.el("tr", {}, S.el("th", { text: S.t("dashboard.area") }), S.el("th", { text: S.t("dashboard.size") }))));
    const sb = S.el("tbody");
    Object.keys(data.storage_bytes || {}).forEach(function (area) {
      sb.appendChild(S.el("tr", {}, S.el("td", { text: area }), S.el("td", { text: fmtBytes(data.storage_bytes[area]) })));
    });
    st.appendChild(sb);
    storageBox.appendChild(st);

    modelsBox.replaceChildren();
    const mt = S.el("table");
    mt.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("dashboard.provider") }), S.el("th", { text: S.t("dashboard.status") }),
      S.el("th", { text: S.t("dashboard.model") }), S.el("th", { text: S.t("dashboard.note") }))));
    const mb = S.el("tbody");
    (data.models || []).forEach(function (model) {
      mb.appendChild(S.el("tr", {},
        S.el("td", { text: model.name }),
        S.el("td", {}, S.el("span", { class: model.available ? "badge badge-ok" : "badge badge-error", text: model.available ? S.t("dashboard.reachable") : S.t("settings.offline") })),
        S.el("td", { text: model.active_model || "–" }),
        S.el("td", { class: "muted", text: model.detail || "" })
      ));
    });
    mt.appendChild(mb);
    modelsBox.appendChild(mt);

    eventsBox.replaceChildren();
    const events = data.events || [];
    if (!events.length) {
      eventsBox.appendChild(S.el("li", { class: "muted", text: S.t("session.no_events") }));
    } else {
      events.forEach(function (event) {
        eventsBox.appendChild(S.el("li", { class: event.level || "info", text: (event.message || "") }));
      });
    }
  }

  function meterRow(label, percent, valueText) {
    const pct = Math.max(0, Math.min(100, Number(percent) || 0));
    const fill = S.el("div", { class: "rec-meter-fill" });
    fill.style.width = pct + "%";
    return S.el("div", { class: "rec-meter-row" },
      S.el("span", { class: "muted", text: label }),
      S.el("div", { class: "rec-meter" }, fill),
      S.el("span", { text: valueText })
    );
  }

  function renderHardware(data) {
    if (!hardwareBox) return;
    const gpu = (data && data.gpu) || {};
    const tr = (data && data.transcription) || {};

    const running = tr.effective_device === "cuda" ? S.t("settings.gpu_cuda") : S.t("settings.cpu");
    const wanted = tr.wanted_device === "cuda" ? S.t("settings.gpu_cuda") : S.t("settings.cpu");
    const cudaUsable = tr.cuda_usable ? S.t("settings.yes") : S.t("settings.no");

    const trCard = S.el("div", { class: "status-card" },
      S.el("strong", { text: S.t("dashboard.transcription") }),
      S.el("span", { text: S.t("dashboard.running_on") + " " + running +
        (tr.effective_compute ? " (" + tr.effective_compute + ")" : "") }),
      S.el("div", { class: "muted", text: S.t("dashboard.wanted_device") + ": " + wanted +
        " · " + S.t("dashboard.cuda_usable") + ": " + cudaUsable })
    );
    if (tr.cuda_available && !tr.cuda_usable) {
      trCard.appendChild(S.el("div", { class: "error-line", text: S.t("dashboard.cuda_not_usable") }));
    }
    if (tr.fallback_reason) {
      trCard.appendChild(S.el("div", { class: "muted",
        text: S.t("dashboard.fallback_reason") + ": " + tr.fallback_reason }));
    }

    const gpuCard = S.el("div", { class: "status-card" });
    if (gpu.available) {
      gpuCard.appendChild(S.el("strong", { text: gpu.name || "GPU" }));
      if (hardwareInfo) {
        hardwareInfo.textContent = (gpu.count > 1 ? gpu.count + " × " : "") + (gpu.name || "");
      }
      gpuCard.appendChild(meterRow(S.t("dashboard.gpu_util"),
        gpu.utilization_percent,
        gpu.utilization_percent == null ? "–" : gpu.utilization_percent + " %"));
      const usedPct = gpu.memory_total_mb
        ? (100 * (gpu.memory_used_mb || 0)) / gpu.memory_total_mb : 0;
      gpuCard.appendChild(meterRow(S.t("dashboard.gpu_memory"), usedPct,
        fmtBytes((gpu.memory_used_mb || 0) * 1024 * 1024) + " / " +
        fmtBytes((gpu.memory_total_mb || 0) * 1024 * 1024)));
      if (gpu.temperature_c != null) {
        gpuCard.appendChild(S.el("div", { class: "muted",
          text: S.t("dashboard.gpu_temp") + ": " + gpu.temperature_c + " °C" }));
      }
    } else {
      gpuCard.appendChild(S.el("strong", { text: "GPU" }));
      gpuCard.appendChild(S.el("span", { text: S.t("dashboard.gpu_none") }));
      if (hardwareInfo) hardwareInfo.textContent = "";
    }

    hardwareBox.replaceChildren(S.el("div", { class: "status-grid" }, trCard, gpuCard));
  }

  async function loadHardware() {
    if (!hardwareBox) return;
    try {
      renderHardware(await S.api("/api/system/gpu"));
    } catch (error) {
      /* GPU-Werte sind optional – Fehler hier nicht störend anzeigen. */
    }
  }

  function progressText(item) {
    if (item.status === "capturing" || item.status === "diarizing" || item.status === "analyzing") {
      return "…";
    }
    return Math.max(0, Math.min(100, Number(item.progress || 0))) + " %";
  }

  function jobLabel(item) {
    if (item.title) return item.title;
    if (item.owner) return item.owner + " · " + String(item.id).slice(0, 8);
    return String(item.id).slice(0, 8);
  }

  // Laufzeit-Zellen zählen live weiter (Server liefert Sekunden + Abrufzeitpunkt).
  function paintElapsed(cell) {
    const now = Date.now();
    const base = Number(cell.dataset.base || 0);
    const at = Number(cell.dataset.at || now);
    const seconds = base + Math.max(0, (now - at) / 1000);
    const prefix = cell.dataset.prefix || "";
    cell.textContent = (prefix ? prefix + " " : "") + S.formatDuration(seconds * 1000);
  }

  function elapsedCell(seconds, prefix) {
    const cell = S.el("td");
    cell.dataset.base = String(Math.max(0, Number(seconds) || 0));
    cell.dataset.at = String(Date.now());
    cell.dataset.prefix = prefix || "";
    paintElapsed(cell);
    return cell;
  }

  function tickElapsed() {
    document.querySelectorAll("#dash-queue td[data-base]").forEach(paintElapsed);
  }

  async function cancelJob(id) {
    if (!window.confirm(S.t("dashboard.queue_confirm_cancel"))) return;
    try {
      await S.jsonPost("/api/system/queue/" + encodeURIComponent(id) + "/cancel", {});
      S.toast(S.t("dashboard.queue_cancelled"), "ok");
      await loadQueue();
    } catch (error) {
      S.toast(S.t("dashboard.queue_cancel_failed") + ": " + error.message, "error");
    }
  }

  async function deleteJob(id) {
    if (!window.confirm(S.t("dashboard.queue_confirm_delete"))) return;
    try {
      await S.api("/api/system/queue/" + encodeURIComponent(id), { method: "DELETE" });
      S.toast(S.t("dashboard.queue_deleted"), "ok");
      await loadQueue();
    } catch (error) {
      S.toast(S.t("dashboard.queue_delete_failed") + ": " + error.message, "error");
    }
  }

  function renderQueue(data) {
    if (!queueBox) return;
    const items = data.queue || [];
    const stuck = Number(data.stuck || 0);
    if (queueInfo) {
      queueInfo.textContent = items.length
        ? items.length + (stuck ? " · " + stuck + " " + S.t("dashboard.queue_stuck") : "")
        : "";
    }
    queueBox.replaceChildren();
    if (!items.length) {
      queueBox.appendChild(S.el("p", { class: "muted", text: S.t("dashboard.queue_empty") }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("nav.recordings") }),
      S.el("th", { text: S.t("dashboard.status") }),
      S.el("th", { text: S.t("dashboard.queue_progress") }),
      S.el("th", { text: S.t("dashboard.queue_age") }),
      S.el("th", { text: S.t("dashboard.queue_idle") }),
      S.el("th", { text: S.t("dashboard.queue_actions") })
    )));
    const body = S.el("tbody");
    items.forEach(function (item) {
      const statusCell = S.el("td", {},
        S.el("span", { class: S.badgeClass(item.status), text: S.statusLabel(item.status) })
      );
      if (item.stuck) {
        statusCell.appendChild(document.createTextNode(" "));
        statusCell.appendChild(S.el("span", { class: "badge badge-warn", text: S.t("dashboard.queue_stuck") }));
      }
      const progressCell = S.el("td", {},
        S.el("strong", { text: progressText(item) }),
        item.stage_message ? S.el("div", { class: "muted", text: item.stage_message }) : null
      );
      const actions = S.el("td", {},
        S.el("button", {
          class: "button danger", type: "button", text: S.t("dashboard.queue_cancel"),
          onclick: function () { cancelJob(item.id); },
        })
      );
      actions.appendChild(document.createTextNode(" "));
      actions.appendChild(S.el("button", {
        class: "button danger", type: "button", text: S.t("dashboard.queue_delete"),
        onclick: function () { deleteJob(item.id); },
      }));
      body.appendChild(S.el("tr", { class: item.stuck ? "queue-row-stuck" : "" },
        S.el("td", { text: jobLabel(item) }),
        statusCell,
        progressCell,
        elapsedCell(
          item.elapsed_seconds,
          S.t(item.elapsed_kind === "running" ? "dashboard.queue_running" : "dashboard.queue_waiting")
        ),
        elapsedCell(item.idle_seconds, ""),
        actions
      ));
    });
    table.appendChild(body);
    queueBox.appendChild(table);
  }

  async function loadQueue() {
    if (!queueBox || queueLoading) return;
    queueLoading = true;
    try {
      const data = await S.api("/api/system/queue");
      renderQueue(data);
    } catch (error) {
      queueBox.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    } finally {
      queueLoading = false;
    }
  }

  async function load() {
    try {
      const data = await S.api("/api/dashboard");
      render(data);
      renderHardware(data);
    } catch (error) {
      cards.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
    await loadQueue();
    timer = window.setTimeout(load, 10000);
  }

  if (refresh) refresh.addEventListener("click", function () {
    if (timer) window.clearTimeout(timer);
    load();
  });
  load();
  window.setInterval(tickElapsed, 1000);
  // GPU-Auslastung/Speicher häufiger aktualisieren als den Gesamtüberblick.
  window.setInterval(loadHardware, 2000);
})();
