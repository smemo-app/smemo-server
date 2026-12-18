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
  const batchMoveGroup = document.getElementById("batch-move-group");
  const batchMoveTarget = document.getElementById("batch-move-target");
  const batchMoveButton = document.getElementById("batch-move");
  const folderTree = document.getElementById("folder-tree");
  const selected = new Set();
  let pollTimer = null;
  let searchTimer = null;
  // Ordner-Verwaltung: flache Liste vom Server, Filter "", "root" oder Ordner-ID.
  let folders = [];
  let folderFilter = "";
  let dragSessionId = "";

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
    if (!file) { S.toast(S.t("index.choose_file"), "error"); return; }
    const title = document.getElementById("title-input").value;
    const language = document.getElementById("language-input").value;
    const autoAnalyze = document.getElementById("auto-analyze-input").checked;
    const speakers = Math.max(0, Number(document.getElementById("speakers-input").value || 0) || 0);
    uploadButton.disabled = true;
    uploadButton.textContent = S.t("index.uploading");
    const setProgress = function (fraction) {
      uploadButton.textContent = S.t("index.uploading") + " " + Math.round(fraction * 100) + " %";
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
      S.toast(S.t("index.upload_ok"), "ok");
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
        text: (session.stage_message || S.t("index.running_short")) + " · " + percent + " %",
      }));
    }
    return cell;
  }

  function starButton(session) {
    const active = !!session.favorite;
    return S.el("button", {
      class: "star-button" + (active ? " active" : ""),
      type: "button",
      title: active ? S.t("index.fav_remove") : S.t("index.fav_add"),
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
        class: "tag", title: tag.label, text: tag.label,
      }));
    });
    return wrap;
  }

  function renderSessions(sessions) {
    tableWrap.replaceChildren();
    if (filterCount) filterCount.textContent = sessions.length + " " + S.t("index.count_unit");
    if (!sessions.length) {
      tableWrap.appendChild(S.el("p", { class: "muted", text: S.t("index.no_match") }));
      return;
    }
    const table = S.el("table");
    const selectAll = S.el("input", {
      type: "checkbox", title: S.t("index.select_all"),
      onChange: function () {
        if (selectAll.checked) sessions.forEach(function (s) { selected.add(s.id); });
        else selected.clear();
        renderSessions(sessions);
        updateBatchCount();
      },
    });
    const header = S.el("tr", {},
      S.el("th", {}, selectAll),
      S.el("th", { text: S.t("index.table_title") }),
      S.el("th", { text: S.t("index.table_status") }),
      S.el("th", { text: S.t("index.table_duration") }),
      S.el("th", { text: S.t("index.table_segments") }),
      S.el("th", { text: S.t("index.table_created") }),
      S.el("th", { text: "" })
    );
    table.appendChild(S.el("thead", {}, header));
    const body = S.el("tbody");
    sessions.forEach(function (session) {
      const link = S.el("a", { href: "/sessions/" + session.id, text: session.title || S.t("index.untitled") });
      const actions = S.el("div", { class: "row" },
        S.el("a", { class: "button ghost", href: "/sessions/" + session.id, text: S.t("common.open") }),
        S.el("button", {
          class: "button ghost",
          type: "button",
          text: S.t("common.rename"),
          onclick: async function () {
            const next = window.prompt(S.t("index.rename_prompt"), session.title || "");
            if (next === null || !next.trim() || next.trim() === session.title) return;
            try {
              await S.jsonPost("/api/sessions/" + session.id, { title: next.trim() }, "PATCH");
              S.toast(S.t("index.renamed"), "ok");
              await reloadAll();
            } catch (error) { S.toast(error.message, "error"); }
          },
        }),
        S.el("button", {
          class: "button danger",
          type: "button",
          text: S.t("common.delete"),
          onclick: async function () {
            if (!window.confirm(S.t("index.confirm_delete"))) return;
            try {
              await S.api("/api/sessions/" + session.id, { method: "DELETE" });
              S.toast(S.t("index.deleted"), "ok");
              load();
            } catch (error) { S.toast(error.message, "error"); }
          },
        })
      );
      const row = S.el("tr", { draggable: "true" },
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
      );
      row.addEventListener("dragstart", function (event) {
        dragSessionId = session.id;
        if (event.dataTransfer) {
          event.dataTransfer.effectAllowed = "move";
          event.dataTransfer.setData("text/plain", session.id);
        }
        row.classList.add("dragging");
      });
      row.addEventListener("dragend", function () {
        dragSessionId = "";
        row.classList.remove("dragging");
      });
      body.appendChild(row);
    });
    table.appendChild(body);
    tableWrap.appendChild(table);
  }

  // Laufende Aufnahmen (vom nativen Client) – auf der Übersicht sichtbar.
  function renderActive(sessions) {
    const counter = document.getElementById("active-count");
    const active = sessions.filter(function (session) { return session.status === "capturing"; });
    if (counter) counter.textContent = active.length ? active.length + " " + S.t("index.active_running") : "";
    if (!activeTable) return;
    activeTable.replaceChildren();
    if (!active.length) {
      activeTable.appendChild(S.el("p", { class: "muted", text: S.t("index.active_none") }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("index.table_title") }),
      S.el("th", { text: S.t("index.source") }),
      S.el("th", { text: S.t("index.table_duration") }),
      S.el("th", { text: S.t("index.live_preview") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    active.forEach(function (session) {
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("a", {
          href: "/sessions/" + session.id,
          text: session.title || S.t("index.untitled"),
        })),
        S.el("td", { text: session.capture_source || "–" }),
        S.el("td", { text: S.formatDuration(session.duration_ms) }),
        S.el("td", { text: session.live ? S.t("users.active") : S.t("users.totp_off") }),
        S.el("td", {}, S.el("a", {
          class: "button ghost",
          href: "/sessions/" + session.id,
          text: S.t("index.view"),
        }))
      ));
    });
    table.appendChild(body);
    activeTable.appendChild(table);
  }

  // --- Ordner (Dateiverwaltung) --------------------------------------------
  function foldersByParent() {
    const map = new Map();
    folders.forEach(function (folder) {
      const key = folder.parent_id || "";
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(folder);
    });
    map.forEach(function (list) {
      list.sort(function (a, b) {
        return String(a.name || "").localeCompare(String(b.name || ""));
      });
    });
    return map;
  }

  function flattenFolders() {
    const map = foldersByParent();
    const out = [];
    function walk(parentKey, depth) {
      (map.get(parentKey) || []).forEach(function (folder) {
        out.push({ folder: folder, depth: depth });
        walk(folder.id, depth + 1);
      });
    }
    walk("", 0);
    return out;
  }

  function folderEntry(label, value, depth) {
    const item = S.el("button", {
      type: "button",
      class: "folder-item" + (folderFilter === value ? " selected" : ""),
      style: "padding-left:" + (8 + depth * 14) + "px",
      text: label,
    });
    item.dataset.folder = value;
    item.addEventListener("click", function () {
      // Erneutes Klicken auf denselben Ordner hebt den Filter auf.
      if (folderFilter === value && value !== "") folderFilter = "";
      else folderFilter = value;
      renderFolderTree();
      load();
    });
    item.addEventListener("dragover", function (event) {
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      item.classList.add("drop-target");
    });
    item.addEventListener("dragleave", function () {
      item.classList.remove("drop-target");
    });
    item.addEventListener("drop", function (event) {
      event.preventDefault();
      item.classList.remove("drop-target");
      const dragged = event.dataTransfer ? event.dataTransfer.getData("text/plain") : dragSessionId;
      moveToFolder(dragged, value);
    });
    return item;
  }

  function renderFolderTree() {
    if (!folderTree) return;
    folderTree.replaceChildren();
    folderTree.appendChild(folderEntry(S.t("index.folder_all"), "", 0));
    folderTree.appendChild(folderEntry(S.t("index.folder_root"), "root", 0));
    const map = foldersByParent();
    const roots = map.get("") || [];
    if (!roots.length) {
      folderTree.appendChild(S.el("p", { class: "muted", text: S.t("index.folder_empty") }));
    }
    function append(folder, depth) {
      folderTree.appendChild(folderEntry(folder.name || "", folder.id, depth));
      (map.get(folder.id) || []).forEach(function (child) {
        append(child, depth + 1);
      });
    }
    roots.forEach(function (folder) {
      append(folder, 1);
    });
  }

  function populateMoveTargets() {
    if (!batchMoveTarget) return;
    const previous = batchMoveTarget.value;
    batchMoveTarget.replaceChildren();
    batchMoveTarget.appendChild(S.el("option", { value: "", text: S.t("index.folder_root") }));
    flattenFolders().forEach(function (entry) {
      batchMoveTarget.appendChild(S.el("option", {
        value: entry.folder.id,
        text: "\u00a0\u00a0".repeat(entry.depth) + (entry.folder.name || ""),
      }));
    });
    if (previous) batchMoveTarget.value = previous;
  }

  async function loadFolders() {
    try {
      const data = await S.api("/api/folders");
      folders = data.folders || [];
    } catch (error) {
      folders = [];
    }
    renderFolderTree();
    populateMoveTargets();
  }

  async function reloadAll() {
    await loadFolders();
    load();
  }

  async function moveToFolder(draggedId, folderValue) {
    let ids;
    if (draggedId && selected.has(draggedId)) ids = Array.from(selected);
    else if (draggedId) ids = [draggedId];
    else ids = Array.from(selected);
    if (!ids.length) return;
    const folderId = folderValue && folderValue !== "root" ? folderValue : null;
    try {
      const data = await S.jsonPost("/api/sessions/move", { ids: ids, folder_id: folderId });
      S.toast(S.t("index.folder_moved").replace("{count}", data.moved), "ok");
      await reloadAll();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function createFolder() {
    const parentId = folderFilter && folderFilter !== "root" ? folderFilter : null;
    const name = window.prompt(S.t("index.folder_new_prompt"), "");
    if (name === null || !name.trim()) return;
    try {
      await S.jsonPost("/api/folders", { name: name.trim(), parent_id: parentId });
      S.toast(S.t("index.folder_created"), "ok");
      await reloadAll();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function renameFolder() {
    if (!folderFilter || folderFilter === "root") {
      S.toast(S.t("index.folder_select_hint"), "error");
      return;
    }
    const folder = folders.find(function (item) { return item.id === folderFilter; });
    if (!folder) return;
    const name = window.prompt(S.t("index.folder_rename_prompt"), folder.name || "");
    if (name === null || !name.trim() || name.trim() === folder.name) return;
    try {
      await S.jsonPost(
        "/api/folders/" + encodeURIComponent(folder.id), { name: name.trim() }, "PATCH"
      );
      S.toast(S.t("index.folder_renamed"), "ok");
      await reloadAll();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function deleteFolder() {
    if (!folderFilter || folderFilter === "root") {
      S.toast(S.t("index.folder_select_hint"), "error");
      return;
    }
    if (!window.confirm(S.t("index.folder_confirm_delete"))) return;
    try {
      await S.api("/api/folders/" + encodeURIComponent(folderFilter), { method: "DELETE" });
      folderFilter = "";
      S.toast(S.t("index.folder_deleted"), "ok");
      await reloadAll();
    } catch (error) {
      S.toast(error.message, "error");
    }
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
    if (folderFilter) params.set("folder", folderFilter);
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
    await loadFolders();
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

  document.getElementById("refresh-button").addEventListener("click", reloadAll);

  const folderNewButton = document.getElementById("folder-new");
  const folderRenameButton = document.getElementById("folder-rename");
  const folderDeleteButton = document.getElementById("folder-delete");
  if (folderNewButton) folderNewButton.addEventListener("click", createFolder);
  if (folderRenameButton) folderRenameButton.addEventListener("click", renameFolder);
  if (folderDeleteButton) folderDeleteButton.addEventListener("click", deleteFolder);

  function updateBatchCount() {
    if (batchCount) batchCount.textContent = selected.size + " " + S.t("index.selected");
    if (batchMoveGroup) batchMoveGroup.classList.toggle("hidden", selected.size === 0);
  }

  async function runBatch(path, payload, okMessage) {
    const ids = Array.from(selected);
    if (!ids.length) { S.toast(S.t("index.no_selected"), "error"); return; }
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
      if (!key) { S.toast(S.t("index.choose_analysis"), "error"); return; }
      runBatch("/api/batch/analyze", { template_key: key }, function (data) { return data.created.length + " gestartet."; });
    });
    if (exportBtn) exportBtn.addEventListener("click", exportZip);
    if (batchMoveButton) batchMoveButton.addEventListener("click", function () {
      const ids = Array.from(selected);
      if (!ids.length) { S.toast(S.t("index.no_selected"), "error"); return; }
      moveToFolder("", batchMoveTarget ? batchMoveTarget.value : "");
    });
    if (remove) remove.addEventListener("click", function () {
      if (!window.confirm(S.t("index.confirm_batch_delete"))) return;
      runBatch("/api/batch/delete", {}, function (data) { return data.deleted.length + " " + S.t("index.batch_deleted"); });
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
      hintEl.textContent = S.t("index.rec_https");
      startBtn.disabled = true;
      return;
    }
    if (!supported()) {
      hintEl.textContent = S.t("index.rec_unsupported");
      startBtn.disabled = true;
      return;
    }
    startBtn.disabled = false;
    // Mikrofon-Berechtigung prüfen und ggf. zum Erlauben auffordern.
    if (navigator.permissions && navigator.permissions.query) {
      navigator.permissions.query({ name: "microphone" }).then(function (result) {
        if (result.state === "denied") {
          hintEl.textContent = S.t("index.mic_blocked");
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
      hintEl.textContent = S.t("index.mic_no_request");
      return;
    }
    permissionBtn.disabled = true;
    hintEl.textContent = S.t("index.mic_requesting");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach(function (track) { track.stop(); });
      hintEl.textContent = S.t("index.mic_granted");
    } catch (error) {
      hintEl.textContent = S.t("index.mic_denied") + " (" + (error && error.name ? error.name : S.t("common.error")) + ").";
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
      if (!micBox.checked && !sysBox.checked) { statusEl.textContent = S.t("index.choose_source"); return; }

      if (micBox.checked) {
        let mic;
        try {
          mic = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (error) {
          hintEl.textContent = S.t("index.mic_not_allowed");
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
            hintEl.textContent = S.t("index.sys_only");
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
          hintEl.textContent = S.t("index.sys_denied");
        }
      }
      if (!Object.keys(analysers).length) { statusEl.textContent = S.t("index.no_source"); return; }

      const mimeType = window.MediaRecorder.isTypeSupported("audio/webm;codecs=opus") ? "audio/webm;codecs=opus" : "";
      recorder = new window.MediaRecorder(destination.stream, mimeType ? { mimeType: mimeType } : undefined);
      chunks = [];
      recorder.ondataavailable = function (event) { if (event.data && event.data.size) chunks.push(event.data); };
      recorder.start(1000);
      startedAt = Date.now();
      timerId = window.setInterval(function () { timerEl.textContent = S.formatTimestamp(Date.now() - startedAt); }, 500);
      startBtn.classList.add("hidden");
      stopBtn.classList.remove("hidden");
      statusEl.textContent = S.t("index.recording");
      meterLoop();
    } catch (error) {
      statusEl.textContent = S.t("index.record_failed") + ": " + (error.message || error);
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
      statusEl.textContent = S.t("index.uploaded_started");
      titleEl.value = "";
      window.setTimeout(function () { window.location.reload(); }, 800);
    } catch (error) {
      statusEl.textContent = "Upload fehlgeschlagen: " + (error.message || error);
    }
  }

  startBtn.addEventListener("click", start);
  stopBtn.addEventListener("click", stopAndUpload);
})();
