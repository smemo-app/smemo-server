/* Übersicht: Upload + Session-Liste. */
(function () {
  "use strict";
  const S = window.Smemo;
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("file-input");
  const fileLabel = document.getElementById("file-label");
  const form = document.getElementById("upload-form");
  const uploadButton = document.getElementById("upload-button");
  const tableWrap = document.getElementById("session-table");
  const activeTable = document.getElementById("active-sessions");
  const filterQ = document.getElementById("filter-q");
  const filterFrom = document.getElementById("filter-from");
  const filterTo = document.getElementById("filter-to");
  const filterTag = document.getElementById("filter-tag");
  const filterFav = document.getElementById("filter-fav");
  const filterSort = document.getElementById("filter-sort");
  const filterCount = document.getElementById("filter-count");
  const batchCount = document.getElementById("batch-count");
  const batchTemplate = document.getElementById("batch-template");
  const selected = new Set();
  let pollTimer = null;
  let searchTimer = null;

  function setFile(file) {
    if (!file) return;
    fileLabel.textContent = file.name + " (" + Math.round(file.size / 1024) + " kB)";
  }

  dropzone.addEventListener("click", function () { fileInput.click(); });
  dropzone.addEventListener("keydown", function (event) {
    if (event.key === "Enter" || event.key === " ") { event.preventDefault(); fileInput.click(); }
  });
  ["dragenter", "dragover"].forEach(function (name) {
    dropzone.addEventListener(name, function (event) {
      event.preventDefault();
      dropzone.classList.add("dragover");
    });
  });
  ["dragleave", "drop"].forEach(function (name) {
    dropzone.addEventListener(name, function (event) {
      event.preventDefault();
      dropzone.classList.remove("dragover");
    });
  });
  dropzone.addEventListener("drop", function (event) {
    const files = event.dataTransfer && event.dataTransfer.files;
    if (files && files.length) { fileInput.files = files; setFile(files[0]); }
  });
  fileInput.addEventListener("change", function () {
    setFile(fileInput.files && fileInput.files[0]);
  });

  function csrfHeader() {
    const match = document.cookie.match(/(?:^|;\s*)smemo_csrf=([^;]+)/);
    return match ? { "X-CSRF-Token": decodeURIComponent(match[1]) } : {};
  }

  // Upload per XHR (echter Fortschritt); blockiert die Seite nicht.
  function uploadFormData(formData, onProgress) {
    return new Promise(function (resolve, reject) {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/sessions");
      xhr.withCredentials = true;
      const csrf = csrfHeader();
      Object.keys(csrf).forEach(function (key) { xhr.setRequestHeader(key, csrf[key]); });
      xhr.upload.onprogress = function (event) {
        if (event.lengthComputable && onProgress) onProgress(event.loaded / event.total);
      };
      xhr.onload = function () {
        if (xhr.status >= 200 && xhr.status < 300) {
          try { resolve(JSON.parse(xhr.responseText)); } catch (error) { resolve({}); }
        } else {
          let detail = "Upload fehlgeschlagen (" + xhr.status + ").";
          try { detail = JSON.parse(xhr.responseText).detail || detail; } catch (error) { /* egal */ }
          reject(new Error(detail));
        }
      };
      xhr.onerror = function () { reject(new Error("Server nicht erreichbar.")); };
      xhr.send(formData);
    });
  }

  // Große Dateien in Chunks (resumierbar); die Verarbeitung läuft im Hintergrund.
  async function uploadResumable(file, meta, onProgress) {
    const created = await S.jsonPost("/api/uploads", {
      filename: file.name,
      size: file.size,
      title: meta.title,
      language: meta.language,
      speakers: meta.speakers,
      auto_analyze: meta.autoAnalyze,
    });
    const uploadId = created.upload_id;
    const CHUNK = 4 * 1024 * 1024;
    let offset = 0;
    while (offset < file.size) {
      const blob = file.slice(offset, offset + CHUNK);
      const response = await fetch("/api/uploads/" + uploadId + "/chunk?offset=" + offset, {
        method: "PUT",
        credentials: "same-origin",
        headers: Object.assign({ "Content-Type": "application/octet-stream" }, csrfHeader()),
        body: blob,
      });
      if (!response.ok) {
        const detail = await response.json().catch(function () { return {}; });
        throw new Error(detail.detail || "Upload-Fehler");
      }
      offset += blob.size;
      if (onProgress) onProgress(offset / file.size);
    }
    return S.jsonPost("/api/uploads/" + uploadId + "/finish", {});
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const file = fileInput.files && fileInput.files[0];
    if (!file) { S.toast("Bitte zuerst eine Audiodatei wählen.", "error"); return; }
    const title = document.getElementById("title-input").value;
    const language = document.getElementById("language-input").value;
    const autoAnalyze = document.getElementById("auto-analyze-input").checked;
    const speakers = Math.max(0, Number(document.getElementById("speakers-input").value || 0) || 0);
    uploadButton.disabled = true;
    uploadButton.textContent = "Lädt hoch …";
    const setProgress = function (fraction) {
      uploadButton.textContent = "Lädt hoch … " + Math.round(fraction * 100) + " %";
    };
    try {
      let detail;
      if (file.size >= 20 * 1024 * 1024) {
        detail = await uploadResumable(
          file, { title: title, language: language, speakers: speakers, autoAnalyze: autoAnalyze }, setProgress
        );
      } else {
        const data = new FormData();
        data.append("file", file);
        data.append("title", title);
        data.append("language", language);
        data.append("auto_analyze", autoAnalyze ? "true" : "false");
        data.append("speakers", String(speakers));
        detail = await uploadFormData(data, setProgress);
      }
      S.toast("Upload erfolgreich – Verarbeitung läuft im Hintergrund.", "ok");
      window.location.href = "/sessions/" + (detail.session ? detail.session.id : "");
    } catch (error) {
      S.toast(error.message, "error");
      uploadButton.disabled = false;
      uploadButton.textContent = "Hochladen & transkribieren";
    }
  });

  function statusCell(session) {
    const cell = S.el("td", {},
      S.el("span", { class: S.badgeClass(session.status), text: S.statusLabel(session.status) })
    );
    if (S.isActive(session.status)) {
      const percent = Number(session.progress || 0);
      const fill = S.el("div", { class: "mini-fill" });
      fill.style.width = Math.max(3, Math.min(100, percent)) + "%";
      cell.appendChild(S.el("div", { class: "mini-progress" }, fill));
      cell.appendChild(S.el("div", {
        class: "muted",
        text: (session.stage_message || "läuft …") + " · " + percent + " %",
      }));
    }
    return cell;
  }

  function starButton(session) {
    const active = !!session.favorite;
    return S.el("button", {
      class: "star-button" + (active ? " active" : ""),
      type: "button",
      title: active ? "Favorit entfernen" : "Als Favorit markieren",
      text: active ? "★" : "☆",
      onclick: async function () {
        try {
          await S.jsonPost("/api/sessions/" + session.id, { favorite: !active }, "PATCH");
          load();
        } catch (error) { S.toast(error.message, "error"); }
      },
    });
  }

  function tagChips(tags) {
    const wrap = S.el("span", { class: "tag-chips" });
    (tags || []).forEach(function (tag) {
      wrap.appendChild(S.el("span", {
        class: "tag", style: S.tagStyle(tag.color), title: tag.label, text: tag.label,
      }));
    });
    return wrap;
  }

  function renderSessions(sessions) {
    tableWrap.replaceChildren();
    if (filterCount) filterCount.textContent = sessions.length + " Aufnahme(n)";
    if (!sessions.length) {
      tableWrap.appendChild(S.el("p", { class: "muted", text: "Keine Aufnahmen für diesen Filter." }));
      return;
    }
    const table = S.el("table");
    const selectAll = S.el("input", {
      type: "checkbox", title: "Alle auswählen",
      onChange: function () {
        if (selectAll.checked) sessions.forEach(function (s) { selected.add(s.id); });
        else selected.clear();
        renderSessions(sessions);
        updateBatchCount();
      },
    });
    const header = S.el("tr", {},
      S.el("th", {}, selectAll),
      S.el("th", { text: "Titel" }),
      S.el("th", { text: "Status" }),
      S.el("th", { text: "Dauer" }),
      S.el("th", { text: "Segmente" }),
      S.el("th", { text: "Erstellt" }),
      S.el("th", { text: "" })
    );
    table.appendChild(S.el("thead", {}, header));
    const body = S.el("tbody");
    sessions.forEach(function (session) {
      const link = S.el("a", { href: "/sessions/" + session.id, text: session.title || "(ohne Titel)" });
      const actions = S.el("div", { class: "row" },
        S.el("a", { class: "button ghost", href: "/sessions/" + session.id, text: "Öffnen" }),
        S.el("button", {
          class: "button danger",
          type: "button",
          text: "Löschen",
          onclick: async function () {
            if (!window.confirm("Aufnahme inklusive Audio löschen?")) return;
            try {
              await S.api("/api/sessions/" + session.id, { method: "DELETE" });
              S.toast("Aufnahme gelöscht.", "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        })
      );
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("input", {
          type: "checkbox", checked: selected.has(session.id) ? "checked" : null,
          onChange: function (event) {
            if (event.target.checked) selected.add(session.id); else selected.delete(session.id);
            updateBatchCount();
          },
        })),
        S.el("td", {},
          S.el("div", { class: "row" }, starButton(session), link),
          session.error ? S.el("div", { class: "error-line", text: session.error }) : null,
          tagChips(session.tags)
        ),
        statusCell(session),
        S.el("td", { text: S.formatDuration(session.duration_ms) }),
        S.el("td", { text: String(session.segment_count || 0) }),
        S.el("td", { text: (session.created_at || "").replace("T", " ").slice(0, 16) }),
        S.el("td", {}, actions)
      ));
    });
    table.appendChild(body);
    tableWrap.appendChild(table);
  }

  // Laufende Aufnahmen (vom nativen Client) – auf der Übersicht sichtbar.
  function renderActive(sessions) {
    const counter = document.getElementById("active-count");
    const active = sessions.filter(function (session) { return session.status === "capturing"; });
    if (counter) counter.textContent = active.length ? active.length + " läuft" : "";
    if (!activeTable) return;
    activeTable.replaceChildren();
    if (!active.length) {
      activeTable.appendChild(S.el("p", { class: "muted", text: "keine aktive Aufnahme" }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: "Titel" }),
      S.el("th", { text: "Quelle" }),
      S.el("th", { text: "Dauer" }),
      S.el("th", { text: "Live-Vorschau" }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    active.forEach(function (session) {
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("a", {
          href: "/sessions/" + session.id,
          text: session.title || "(ohne Titel)",
        })),
        S.el("td", { text: session.capture_source || "–" }),
        S.el("td", { text: S.formatDuration(session.duration_ms) }),
        S.el("td", { text: session.live ? "aktiv" : "aus" }),
        S.el("td", {}, S.el("a", {
          class: "button ghost",
          href: "/sessions/" + session.id,
          text: "Ansehen",
        }))
      ));
    });
    table.appendChild(body);
    activeTable.appendChild(table);
  }

  function currentQuery() {
    const params = new URLSearchParams();
    const q = filterQ ? filterQ.value.trim() : "";
    if (q) params.set("q", q);
    if (filterFrom && filterFrom.value) params.set("created_from", filterFrom.value);
    if (filterTo && filterTo.value) params.set("created_to", filterTo.value);
    if (filterTag && filterTag.value) params.set("tag", filterTag.value);
    if (filterFav && filterFav.checked) params.set("favorite", "1");
    if (filterSort && filterSort.value) {
      const parts = filterSort.value.split(":");
      params.set("sort", parts[0] || "created_at");
      params.set("direction", parts[1] || "desc");
    }
    const text = params.toString();
    return text ? "?" + text : "";
  }

  async function load() {
    if (pollTimer) { window.clearTimeout(pollTimer); pollTimer = null; }
    try {
      const data = await S.api("/api/sessions" + currentQuery());
      const sessions = data.sessions || [];
      renderActive(sessions);
      renderSessions(sessions);
      const active = sessions.some(function (session) { return S.isActive(session.status); });
      if (active) pollTimer = window.setTimeout(load, 1500);
    } catch (error) {
      tableWrap.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
      if (activeTable) {
        activeTable.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
      }
    }
  }

  function reloadSoon() {
    if (searchTimer) window.clearTimeout(searchTimer);
    searchTimer = window.setTimeout(load, 300);
  }

  async function initFilters() {
    if (filterTag) {
      try {
        const data = await S.api("/api/tags");
        (data.tags || []).forEach(function (tag) {
          filterTag.appendChild(S.el("option", { value: tag.id, text: tag.label }));
        });
      } catch (error) {
        /* Tag-Liste ist optional */
      }
    }
    load();
  }

  if (filterQ) filterQ.addEventListener("input", reloadSoon);
  if (filterFrom) filterFrom.addEventListener("change", load);
  if (filterTo) filterTo.addEventListener("change", load);
  if (filterTag) filterTag.addEventListener("change", load);
  if (filterFav) filterFav.addEventListener("change", load);
  if (filterSort) filterSort.addEventListener("change", load);
  const resetFilters = document.getElementById("filter-reset");
  if (resetFilters) {
    resetFilters.addEventListener("click", function () {
      if (filterQ) filterQ.value = "";
      if (filterFrom) filterFrom.value = "";
      if (filterTo) filterTo.value = "";
      if (filterTag) filterTag.value = "";
      if (filterFav) filterFav.checked = false;
      if (filterSort) filterSort.value = "created_at:desc";
      load();
    });
  }

  document.getElementById("refresh-button").addEventListener("click", load);

  function updateBatchCount() {
    if (batchCount) batchCount.textContent = selected.size + " ausgewählt";
  }

  async function runBatch(path, payload, okMessage) {
    const ids = Array.from(selected);
    if (!ids.length) { S.toast("Keine Aufnahmen ausgewählt.", "error"); return; }
    try {
      const data = await S.jsonPost(path, Object.assign({ ids: ids }, payload || {}));
      S.toast(okMessage(data), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  }

  function csrfHeader() {
    const match = document.cookie.match(/(?:^|;\s*)smemo_csrf=([^;]+)/);
    return match ? { "X-CSRF-Token": decodeURIComponent(match[1]) } : {};
  }

  async function exportZip() {
    const ids = Array.from(selected);
    if (!ids.length) { S.toast("Keine Aufnahmen ausgewählt.", "error"); return; }
    try {
      const headers = Object.assign({ "Content-Type": "application/json" }, csrfHeader());
      const response = await fetch("/api/sessions/export", {
        method: "POST", credentials: "same-origin", headers: headers,
        body: JSON.stringify({ ids: ids }),
      });
      if (!response.ok) {
        const detail = await response.json().catch(function () { return {}; });
        throw new Error(detail.detail || "Export fehlgeschlagen.");
      }
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "smemo-export.zip";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (error) { S.toast(error.message, "error"); }
  }

  (function initBatch() {
    const reprocess = document.getElementById("batch-reprocess");
    const analyze = document.getElementById("batch-analyze");
    const exportBtn = document.getElementById("batch-export");
    const remove = document.getElementById("batch-delete");
    if (reprocess) reprocess.addEventListener("click", function () {
      runBatch("/api/batch/reprocess", {}, function (data) { return data.started.length + " eingeplant."; });
    });
    if (analyze) analyze.addEventListener("click", function () {
      const key = batchTemplate ? batchTemplate.value : "";
      if (!key) { S.toast("Bitte eine Auswertung wählen.", "error"); return; }
      runBatch("/api/batch/analyze", { template_key: key }, function (data) { return data.created.length + " gestartet."; });
    });
    if (exportBtn) exportBtn.addEventListener("click", exportZip);
    if (remove) remove.addEventListener("click", function () {
      if (!window.confirm("Ausgewählte Aufnahmen inkl. Audio löschen?")) return;
      runBatch("/api/batch/delete", {}, function (data) { return data.deleted.length + " gelöscht."; });
    });
    if (batchTemplate) {
      S.api("/api/prompts").then(function (data) {
        (data.prompts || []).forEach(function (prompt) {
          batchTemplate.appendChild(S.el("option", { value: prompt.key, text: prompt.title }));
        });
      }).catch(function () { /* optional */ });
    }
    updateBatchCount();
  })();

  initFilters();
})();

/* Browser-Aufnahme (Plan 05): Mikrofon + optional Systemsound, Pegel immer sichtbar. */
(function () {
  "use strict";
  const S = window.Smemo;
  const openBtn = document.getElementById("record-open");
  const panel = document.getElementById("recorder-panel");
  if (!openBtn || !panel) return;
  const micBox = document.getElementById("rec-mic");
  const sysBox = document.getElementById("rec-sys");
  const startBtn = document.getElementById("rec-start");
  const stopBtn = document.getElementById("rec-stop");
  const timerEl = document.getElementById("rec-timer");
  const titleEl = document.getElementById("rec-title");
  const statusEl = document.getElementById("rec-status");
  const hintEl = document.getElementById("rec-hint");
  const levelMic = document.getElementById("rec-level-mic");
  const levelSys = document.getElementById("rec-level-sys");

  let recorder = null;
  let chunks = [];
  let audioCtx = null;
  let analysers = {};
  let rafId = null;
  let timerId = null;
  let startedAt = 0;
  let streams = [];

  function supported() {
    return !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder);
  }

  openBtn.addEventListener("click", function () {
    panel.classList.toggle("hidden");
    if (!window.isSecureContext) {
      hintEl.textContent = "Aufnahme funktioniert nur über HTTPS oder localhost. Über http://<IP> blockiert der Browser das Mikrofon meist ohne Nachfrage – bitte per https:// oder http://localhost öffnen.";
      startBtn.disabled = true;
      return;
    }
    if (!supported()) {
      hintEl.textContent = "Dieser Browser unterstützt keine Aufnahme (navigator.mediaDevices fehlt).";
      startBtn.disabled = true;
      return;
    }
    startBtn.disabled = false;
    // Mikrofon-Berechtigung prüfen und ggf. zum Erlauben auffordern.
    if (navigator.permissions && navigator.permissions.query) {
      navigator.permissions.query({ name: "microphone" }).then(function (result) {
        if (result.state === "denied") {
          hintEl.textContent = "Mikrofon-Zugriff ist blockiert – bitte im Browser (Schloss-Symbol) erlauben.";
        } else if (result.state === "prompt") {
          hintEl.textContent = "Beim Start fragt der Browser nach Mikrofon-Zugriff.";
        } else {
          hintEl.textContent = "";
        }
      }).catch(function () { /* Permissions-API nicht unterstützt */ });
    }
  });

  const permissionBtn = document.getElementById("rec-permission");
  if (permissionBtn) permissionBtn.addEventListener("click", async function () {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      hintEl.textContent = "Dieser Browser kann keine Mikrofon-Berechtigung anfragen (kein HTTPS/localhost?).";
      return;
    }
    permissionBtn.disabled = true;
    hintEl.textContent = "Frage Mikrofon-Zugriff an …";
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach(function (track) { track.stop(); });
      hintEl.textContent = "Mikrofon-Zugriff erlaubt.";
    } catch (error) {
      hintEl.textContent = "Mikrofon-Zugriff abgelehnt/nicht möglich (" + (error && error.name ? error.name : "Fehler") + ").";
    } finally {
      permissionBtn.disabled = false;
    }
  });

  function setMeter(element, value) {
    if (element) element.style.width = Math.round(Math.max(0, Math.min(1, value)) * 100) + "%";
  }

  function meterLoop() {
    rafId = window.requestAnimationFrame(meterLoop);
    Object.keys(analysers).forEach(function (key) {
      const analyser = analysers[key];
      const buffer = new Uint8Array(analyser.frequencyBinCount);
      analyser.getByteTimeDomainData(buffer);
      let peak = 0;
      for (let i = 0; i < buffer.length; i += 1) {
        const value = Math.abs(buffer[i] - 128) / 128;
        if (value > peak) peak = value;
      }
      setMeter(key === "mic" ? levelMic : levelSys, peak);
    });
  }

  function stopMeters() {
    if (rafId) window.cancelAnimationFrame(rafId);
    rafId = null;
    setMeter(levelMic, 0);
    setMeter(levelSys, 0);
  }

  function stopTracks() {
    streams.forEach(function (stream) { stream.getTracks().forEach(function (track) { track.stop(); }); });
    streams = [];
    if (audioCtx) { audioCtx.close(); audioCtx = null; }
  }

  function csrfHeader() {
    const match = document.cookie.match(/(?:^|;\s*)smemo_csrf=([^;]+)/);
    return match ? { "X-CSRF-Token": decodeURIComponent(match[1]) } : {};
  }

  async function start() {
    try {
      statusEl.textContent = "";
      streams = [];
      analysers = {};
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const destination = audioCtx.createMediaStreamDestination();
      if (!micBox.checked && !sysBox.checked) { statusEl.textContent = "Bitte eine Quelle wählen."; return; }

      if (micBox.checked) {
        let mic;
        try {
          mic = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (error) {
          hintEl.textContent = "Mikrofon-Zugriff nicht erlaubt. Bitte im Browser (Schloss-Symbol) erlauben und erneut starten.";
          statusEl.textContent = "";
          return;
        }
        streams.push(mic);
        const source = audioCtx.createMediaStreamSource(mic);
        const analyser = audioCtx.createAnalyser();
        analyser.fftSize = 512;
        source.connect(analyser);
        source.connect(destination);
        analysers.mic = analyser;
      }
      if (sysBox.checked) {
        try {
          const display = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: true });
          const audioTracks = display.getAudioTracks();
          if (!audioTracks.length) {
            hintEl.textContent = "Kein Systemsound ausgewählt – es wird nur das Mikrofon aufgenommen.";
            display.getTracks().forEach(function (track) { track.stop(); });
          } else {
            streams.push(display);
            const source = audioCtx.createMediaStreamSource(new MediaStream(audioTracks));
            const analyser = audioCtx.createAnalyser();
            analyser.fftSize = 512;
            source.connect(analyser);
            source.connect(destination);
            analysers.sys = analyser;
          }
        } catch (error) {
          hintEl.textContent = "Systemsound-Zugriff verweigert – es wird nur das Mikrofon aufgenommen.";
        }
      }
      if (!Object.keys(analysers).length) { statusEl.textContent = "Keine Quelle verfügbar."; return; }

      const mimeType = window.MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "";
      recorder = new window.MediaRecorder(destination.stream, mimeType ? { mimeType: mimeType } : undefined);
      chunks = [];
      recorder.ondataavailable = function (event) { if (event.data && event.data.size) chunks.push(event.data); };
      recorder.start(1000);
      startedAt = Date.now();
      timerId = window.setInterval(function () { timerEl.textContent = S.formatTimestamp(Date.now() - startedAt); }, 500);
      startBtn.classList.add("hidden");
      stopBtn.classList.remove("hidden");
      statusEl.textContent = "Aufnahme läuft …";
      meterLoop();
    } catch (error) {
      statusEl.textContent = "Aufnahme fehlgeschlagen: " + (error.message || error);
    }
  }

  async function uploadBlob(blob, filename, title) {
    const created = await S.jsonPost("/api/uploads", { filename: filename, size: blob.size, title: title });
    const uploadId = created.upload_id;
    const CHUNK = 4 * 1024 * 1024;
    let offset = 0;
    while (offset < blob.size) {
      const part = blob.slice(offset, offset + CHUNK);
      const buffer = await part.arrayBuffer();
      const response = await fetch("/api/uploads/" + uploadId + "/chunk?offset=" + offset, {
        method: "PUT", credentials: "same-origin",
        headers: Object.assign({ "Content-Type": "application/octet-stream" }, csrfHeader()),
        body: buffer,
      });
      if (!response.ok) {
        const detail = await response.json().catch(function () { return {}; });
        throw new Error(detail.detail || "Upload-Fehler");
      }
      offset += part.size;
      statusEl.textContent = "Lade hoch … " + Math.round((offset / blob.size) * 100) + " %";
    }
    return S.jsonPost("/api/uploads/" + uploadId + "/finish", {});
  }

  async function stopAndUpload() {
    if (!recorder) return;
    const stopped = new Promise(function (resolve) { recorder.onstop = resolve; });
    recorder.stop();
    await stopped;
    window.clearInterval(timerId);
    stopMeters();
    stopTracks();
    startBtn.classList.remove("hidden");
    stopBtn.classList.add("hidden");
    const blob = new Blob(chunks, { type: (recorder.mimeType || "audio/webm").split(";")[0] });
    recorder = null;
    const ext = blob.type.indexOf("mp4") !== -1 ? "m4a" : "webm";
    statusEl.textContent = "Lade hoch (" + Math.round(blob.size / 1024) + " kB) …";
    try {
      await uploadBlob(blob, "aufnahme." + ext, titleEl.value.trim());
      statusEl.textContent = "Hochgeladen – Verarbeitung gestartet.";
      titleEl.value = "";
      window.setTimeout(function () { window.location.reload(); }, 800);
    } catch (error) {
      statusEl.textContent = "Upload fehlgeschlagen: " + (error.message || error);
    }
  }

  startBtn.addEventListener("click", start);
  stopBtn.addEventListener("click", stopAndUpload);
})();
