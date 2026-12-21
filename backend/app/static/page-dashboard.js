/* Betriebs-Dashboard (Plan 08) inkl. Admin-Warteschlange. */
(function () {
  "use strict";
  const S = window.Smemo;
  const cards = document.getElementById("dash-cards");
  const queueBox = document.getElementById("dash-queue");
  const queueInfo = document.getElementById("dash-queue-info");
  const storageBox = document.getElementById("dash-storage");
  const modelsBox = document.getElementById("dash-models");
  const taskModelsBox = document.getElementById("dash-task-models");
  const hardwareRecBox = document.getElementById("dash-hardware-rec");
  const taskLogBox = document.getElementById("dash-task-log");
  const eventsBox = document.getElementById("dash-events");
  const hardwareBox = document.getElementById("dash-hardware");
  const hardwareInfo = document.getElementById("dash-hardware-info");
  const refresh = document.getElementById("dash-refresh");
  const pauseBtn = document.getElementById("dash-queue-pause");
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

    renderTaskModels(data);
    renderHardwareRec(data);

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

  // Aufgaben je Modell (welches Modell übernimmt welche Aufgabe).
  function renderTaskModels(data) {
    if (!taskModelsBox) return;
    const byModel = data.task_models || {};
    const models = Object.keys(byModel);
    taskModelsBox.replaceChildren();
    if (!models.length) {
      taskModelsBox.appendChild(
        S.el("p", { class: "muted", text: S.t("dashboard.task_models.none") })
      );
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("dashboard.task_log.model") }),
      S.el("th", { text: S.t("settings.task_models.tasks_col") })
    )));
    const body = S.el("tbody");
    models.sort().forEach(function (model) {
      const tasks = (byModel[model] || []).map(taskLabel).join(", ");
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("code", { text: model })),
        S.el("td", { text: tasks })
      ));
    });
    table.appendChild(body);
    taskModelsBox.appendChild(table);
  }

  // Hardware + Modell-Empfehlungen je Stufe (low/medium/high).
  function renderHardwareRec(data) {
    if (!hardwareRecBox) return;
    const report = data.hardware || {};
    const hw = report.hardware || {};
    const tiers = report.tiers || {};
    const current = (report.recommended && report.recommended.tier) || hw.tier || "";
    hardwareRecBox.replaceChildren();

    const gpuText = hw.gpu_name
      ? hw.gpu_name + (hw.vram_gb ? " (" + hw.vram_gb + " GB " + S.t("dashboard.hardware_rec.vram") + ")" : "")
      : S.t("dashboard.hardware_rec.none");
    hardwareRecBox.appendChild(S.el("p", { class: "muted",
      text: S.t("dashboard.hardware_rec.detected") + ": "
        + (hw.cpu_cores || "?") + " " + S.t("dashboard.hardware_rec.cpu")
        + " · " + (hw.ram_gb || "?") + " GB " + S.t("dashboard.hardware_rec.ram")
        + " · " + S.t("dashboard.hardware_rec.gpu") + ": " + gpuText
    }));

    const grid = S.el("div", { class: "hw-grid" });
    ["low", "medium", "high"].forEach(function (tier) {
      const rec = tiers[tier];
      if (!rec) return;
      const card = S.el("div", { class: "hw-card" + (tier === current ? " current" : "") });
      card.appendChild(S.el("h4", { text: rec.label || tier }));
      const table = S.el("table");
      const tbody = S.el("tbody");
      Object.keys(rec.tasks || {}).forEach(function (task) {
        tbody.appendChild(S.el("tr", {},
          S.el("td", { text: taskLabel(task) }),
          S.el("td", {}, S.el("code", { text: rec.tasks[task] }))
        ));
      });
      table.appendChild(tbody);
      card.appendChild(table);
      card.appendChild(S.el("div", { class: "hw-line",
        text: S.t("dashboard.hardware_rec.embedding") + ": " + (rec.embedding || "–") }));
      card.appendChild(S.el("button", {
        class: "button ghost hw-apply", type: "button",
        text: S.t("dashboard.hardware_rec.apply"),
        onclick: function () { applyRecommendation(tier, card); },
      }));
      grid.appendChild(card);
    });
    hardwareRecBox.appendChild(grid);
  }

  async function applyRecommendation(tier, card) {
    try {
      await S.jsonPost("/api/llm/tasks/apply-recommendation", { tier: tier });
      S.toast(S.t("dashboard.hardware_rec.applied"), "ok");
      load();
    } catch (error) {
      S.toast(error.message, "error");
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

  function taskLabel(task) {
    const key = "settings.task_models.short_" + task;
    const label = S.t(key);
    return label === key ? task : label;
  }

  function renderTaskLog(data) {
    if (!taskLogBox) return;
    const entries = (data && data.entries) || [];
    taskLogBox.replaceChildren();
    if (!entries.length) {
      taskLogBox.appendChild(
        S.el("p", { class: "muted", text: S.t("dashboard.task_log.empty") })
      );
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("logs.time") }),
      S.el("th", { text: S.t("dashboard.task_log.task") }),
      S.el("th", { text: S.t("dashboard.task_log.model") }),
      S.el("th", { text: S.t("dashboard.task_log.location") }),
      S.el("th", { text: S.t("dashboard.task_log.duration") }),
      S.el("th", { text: S.t("dashboard.task_log.status") })
    )));
    const body = S.el("tbody");
    entries.forEach(function (entry) {
      const statusOk = entry.status === "ok";
      body.appendChild(S.el("tr", {},
        S.el("td", { class: "muted", text: (entry.started_at || "").replace("T", " ").slice(0, 19) }),
        S.el("td", { text: taskLabel(entry.task) }),
        S.el("td", {}, S.el("code", { text: entry.model || "–" })),
        S.el("td", { class: "muted", text: entry.location || "–" }),
        S.el("td", { class: "muted", text: S.formatDuration(entry.duration_ms || 0) }),
        S.el("td", {}, S.el("span", {
          class: statusOk ? "badge badge-ok" : "badge badge-error",
          text: statusOk ? "ok" : (entry.status || "–"),
        }))
      ));
    });
    table.appendChild(body);
    taskLogBox.appendChild(table);
  }

  async function loadTaskLog() {
    if (!taskLogBox) return;
    try {
      renderTaskLog(await S.api("/api/llm/task-log?limit=50"));
    } catch (error) {
      taskLogBox.replaceChildren(
        S.el("p", { class: "muted", text: S.t("dashboard.task_log.empty") })
      );
    }
  }

  function progressText(item) {
    if (item.kind === "analysis") {
      return "…";
    }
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

  function kindLabel(kind) {
    if (kind === "analysis") return S.t("dashboard.queue_kind_analysis");
    if (kind === "chat") return S.t("dashboard.queue_kind_chat");
    return S.t("dashboard.queue_kind_session");
  }

  function priorityLabel(priority) {
    if (Number(priority) === 1) return S.t("dashboard.queue_priority_high");
    if (Number(priority) === 3) return S.t("dashboard.queue_priority_low");
    return S.t("dashboard.queue_priority_normal");
  }

  function prioritySelect(item) {
    const select = S.el("select", {
      class: "queue-priority", "aria-label": S.t("dashboard.queue_priority"),
    });
    [1, 2, 3].forEach(function (value) {
      const option = S.el("option", { value: String(value), text: priorityLabel(value) });
      if (Number(item.priority) === value) option.selected = true;
      select.appendChild(option);
    });
    select.addEventListener("change", function () { setPriority(item, select.value); });
    return select;
  }

  async function setPriority(item, priority) {
    try {
      await S.jsonPost(
        "/api/system/queue/" + item.kind + "/" + encodeURIComponent(item.id) + "/priority",
        { priority: Number(priority) }
      );
      S.toast(S.t("dashboard.queue_priority_set"), "ok");
      await loadQueue();
    } catch (error) {
      S.toast(S.t("dashboard.queue_priority_failed") + ": " + error.message, "error");
    }
  }

  async function moveJob(item, delta) {
    try {
      await S.jsonPost(
        "/api/system/queue/" + item.kind + "/" + encodeURIComponent(item.id) + "/move",
        { delta: delta }
      );
      await loadQueue();
    } catch (error) {
      S.toast(S.t("dashboard.queue_move_failed") + ": " + error.message, "error");
    }
  }

  async function togglePause(paused) {
    try {
      await S.jsonPost("/api/system/queue/" + (paused ? "resume" : "pause"), {});
      await loadQueue();
    } catch (error) {
      S.toast(S.t("dashboard.queue_pause_failed") + ": " + error.message, "error");
    }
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

  async function cancelJob(item) {
    if (!window.confirm(S.t("dashboard.queue_confirm_cancel"))) return;
    try {
      if (item.kind === "analysis") {
        await S.jsonPost("/api/system/queue/analysis/" + encodeURIComponent(item.id) + "/cancel", {});
      } else {
        await S.jsonPost("/api/system/queue/" + encodeURIComponent(item.id) + "/cancel", {});
      }
      S.toast(S.t("dashboard.queue_cancelled"), "ok");
      await loadQueue();
    } catch (error) {
      S.toast(S.t("dashboard.queue_cancel_failed") + ": " + error.message, "error");
    }
  }

  async function deleteJob(item) {
    if (!window.confirm(S.t("dashboard.queue_confirm_delete"))) return;
    try {
      if (item.kind === "analysis") {
        await S.api("/api/system/queue/analysis/" + encodeURIComponent(item.id), { method: "DELETE" });
      } else {
        await S.api("/api/system/queue/" + encodeURIComponent(item.id), { method: "DELETE" });
      }
      S.toast(S.t("dashboard.queue_deleted"), "ok");
      await loadQueue();
    } catch (error) {
      S.toast(S.t("dashboard.queue_delete_failed") + ": " + error.message, "error");
    }
  }

  function positionCell(item) {
    if (item.running) {
      return S.el("td", { text: S.t("dashboard.queue_running") });
    }
    const cell = S.el("td");
    if (item.queue_position != null) {
      cell.appendChild(S.el("strong", { text: "#" + item.queue_position }));
    } else {
      cell.appendChild(document.createTextNode(S.t("dashboard.queue_no_position")));
    }
    if (item.effective_priority != null && Number(item.effective_priority) < Number(item.priority)) {
      cell.appendChild(document.createTextNode(" "));
      cell.appendChild(S.el("span", {
        class: "badge badge-warn",
        text: priorityLabel(item.effective_priority),
      }));
    }
    return cell;
  }

  function renderQueue(data) {
    if (!queueBox) return;
    const items = data.queue || [];
    const stuck = Number(data.stuck || 0);
    const scheduler = data.scheduler || {};
    const paused = Boolean(scheduler.paused);
    if (pauseBtn) {
      pauseBtn.textContent = S.t(paused ? "dashboard.queue_resume" : "dashboard.queue_pause");
      pauseBtn.dataset.paused = paused ? "1" : "";
    }
    if (queueInfo) {
      const parts = [];
      if (items.length) parts.push(String(items.length));
      if (stuck) parts.push(stuck + " " + S.t("dashboard.queue_stuck"));
      if (paused) parts.push(S.t("dashboard.queue_paused"));
      if (scheduler.throttled) parts.push(S.t("dashboard.queue_throttled"));
      queueInfo.textContent = parts.join(" · ");
    }
    queueBox.replaceChildren();
    if (!items.length) {
      queueBox.appendChild(S.el("p", { class: "muted", text: S.t("dashboard.queue_empty") }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("dashboard.queue_type") }),
      S.el("th", { text: S.t("nav.recordings") }),
      S.el("th", { text: S.t("dashboard.status") }),
      S.el("th", { text: S.t("dashboard.queue_priority") }),
      S.el("th", { text: S.t("dashboard.queue_position") }),
      S.el("th", { text: S.t("dashboard.queue_progress") }),
      S.el("th", { text: S.t("dashboard.queue_age") }),
      S.el("th", { text: S.t("dashboard.queue_idle") }),
      S.el("th", { text: S.t("dashboard.queue_actions") })
    )));
    const body = S.el("tbody");
    items.forEach(function (item) {
      const isAnalysis = item.kind === "analysis";
      const statusKey = isAnalysis && item.status === "running" ? "queued" : item.status;
      const statusText = isAnalysis
        ? S.t(item.running ? "dashboard.queue_running" : "dashboard.queue_waiting")
        : S.statusLabel(item.status);
      const statusCell = S.el("td", {},
        S.el("span", { class: S.badgeClass(statusKey), text: statusText })
      );
      if (item.stuck) {
        statusCell.appendChild(document.createTextNode(" "));
        statusCell.appendChild(S.el("span", { class: "badge badge-warn", text: S.t("dashboard.queue_stuck") }));
      }
      const progressCell = S.el("td", {},
        S.el("strong", { text: progressText(item) }),
        item.stage_message ? S.el("div", { class: "muted", text: item.stage_message }) : null
      );
      const actions = S.el("td");
      if (item.kind !== "chat" && item.waiting) {
        actions.appendChild(S.el("button", {
          class: "button ghost", type: "button", text: "↑",
          title: S.t("dashboard.queue_move_up"),
          onclick: function () { moveJob(item, -1); },
        }));
        actions.appendChild(document.createTextNode(" "));
        actions.appendChild(S.el("button", {
          class: "button ghost", type: "button", text: "↓",
          title: S.t("dashboard.queue_move_down"),
          onclick: function () { moveJob(item, 1); },
        }));
        actions.appendChild(document.createTextNode(" "));
      }
      if (item.kind !== "chat") {
        actions.appendChild(S.el("button", {
          class: "button danger", type: "button", text: S.t("dashboard.queue_cancel"),
          onclick: function () { cancelJob(item); },
        }));
        actions.appendChild(document.createTextNode(" "));
        actions.appendChild(S.el("button", {
          class: "button danger", type: "button", text: S.t("dashboard.queue_delete"),
          onclick: function () { deleteJob(item); },
        }));
      }
      body.appendChild(S.el("tr", { class: item.stuck ? "queue-row-stuck" : "" },
        S.el("td", { class: "muted", text: kindLabel(item.kind) }),
        S.el("td", { text: jobLabel(item) }),
        statusCell,
        S.el("td", { class: "queue-priority-cell" }, prioritySelect(item)),
        positionCell(item),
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
    await loadTaskLog();
    timer = window.setTimeout(load, 10000);
  }

  if (refresh) refresh.addEventListener("click", function () {
    if (timer) window.clearTimeout(timer);
    load();
  });
  if (pauseBtn) pauseBtn.addEventListener("click", function () {
    togglePause(pauseBtn.dataset.paused === "1");
  });
  load();
  window.setInterval(tickElapsed, 1000);
  // GPU-Auslastung/Speicher häufiger aktualisieren als den Gesamtüberblick.
  window.setInterval(loadHardware, 2000);
})();
