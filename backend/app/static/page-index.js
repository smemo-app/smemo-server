/* Übersicht: Upload + Datei-Baum (Ordner und Aufnahmen zusammen). */
(function () {
  "use strict";
  const S = window.Smemo;
  const dropzone = document.getElementById("dropzone");
  const fileInput = document.getElementById("file-input");
  const fileLabel = document.getElementById("file-label");
  const form = document.getElementById("upload-form");
  const uploadButton = document.getElementById("upload-button");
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
  const batchMoveTarget = document.getElementById("batch-move-target");
  const batchMoveButton = document.getElementById("batch-move");
  const fileTree = document.getElementById("file-tree");
  const latestList = document.getElementById("latest-list");
  const folderHint = document.getElementById("folder-selection-hint");
  const selected = new Set();
  let pollTimer = null;
  let searchTimer = null;
  // Datei-Baum: Ordner + Aufnahmen zusammen. Ordner sind standardmäßig offen;
  // der zugeklappte Zustand liegt im Cookie ``smemo_collapse`` (bleibt beim
  // Neuladen und in neuen Sitzungen erhalten) – siehe ``S.getCollapse``.
  let folders = [];
  let sessions = [];
  let selectedFolder = "";
  let dragSessionId = "";
  // Anzahl der Aufnahmen im Schnellzugriff oberhalb des Baums.
  const LATEST_COUNT = 5;

  // Sprachen: feste Codes bzw. "auto:single"/"auto:multi". Die Auswahl wird
  // beim Upload in ``language`` + ``language_mode`` zerlegt (siehe ``parseLanguage``).
  const languageInput = document.getElementById("language-input");
  const FIXED_LANGUAGES = [
    { code: "de", flag: "🇩🇪", label: "Deutsch" },
    { code: "gsw", flag: "🇨🇭", label: "Schweizerdeutsch (Mundart)" },
    { code: "en", flag: "🇬🇧", label: "Englisch" },
    { code: "fr", flag: "🇫🇷", label: "Französisch" },
    { code: "it", flag: "🇮🇹", label: "Italienisch" },
    { code: "es", flag: "🇪🇸", label: "Spanisch" },
    { code: "pt", flag: "🇵🇹", label: "Portugiesisch" },
    { code: "nl", flag: "🇳🇱", label: "Niederländisch" },
    { code: "pl", flag: "🇵🇱", label: "Polnisch" },
    { code: "tr", flag: "🇹🇷", label: "Türkisch" },
    { code: "ru", flag: "🇷🇺", label: "Russisch" },
    { code: "uk", flag: "🇺🇦", label: "Ukrainisch" },
    { code: "zh", flag: "🇨🇳", label: "Chinesisch" },
    { code: "ja", flag: "🇯🇵", label: "Japanisch" },
    { code: "ar", flag: "🇸🇦", label: "Arabisch" },
  ];

  // Select-Wert -> Backend-Felder. Feste Codes sind immer einsprachig.
  function parseLanguage(value) {
    const text = String(value || "");
    if (text === "auto:multi") return { language: "", mode: "multi" };
    if (text.indexOf("auto:") === 0) return { language: "", mode: "single" };
    return { language: text, mode: "single" };
  }

  // Bestätigungs-Modal beim Umschalten auf die automatische Erkennung: Wer die
  // Sprache kennt, kann sie direkt festlegen – das spart Zeit. Ohne Auswahl
  // bleibt es automatisch (Esc/Hintergrund/"Trotzdem automatisch").
  let languageModal = null;
  let languageModalSelect = null;

  function buildLanguageModal() {
    if (languageModal) return;
    languageModalSelect = S.el("select", {});
    languageModalSelect.appendChild(S.el("option", {
      value: "", text: S.t("lang.confirm_default", "Automatisch lassen"),
    }));
    FIXED_LANGUAGES.forEach(function (item) {
      languageModalSelect.appendChild(S.el("option", {
        value: item.code, text: item.flag + " " + item.label,
      }));
    });
    const card = S.el("div", { class: "modal-card" },
      S.el("header", { class: "modal-head" },
        S.el("strong", { text: S.t("lang.confirm_title") })
      ),
      S.el("p", { class: "muted", text: S.t("lang.confirm_hint") }),
      S.el("label", {}, S.t("session.language_label", "Sprache"), languageModalSelect),
      S.el("div", { class: "row wrap mt-12" },
        S.el("button", {
          type: "button", class: "button primary", text: S.t("lang.confirm_use"),
          onclick: function () {
            const value = languageModalSelect.value;
            if (value && languageInput) languageInput.value = value;
            closeLanguageModal();
          },
        }),
        S.el("button", {
          type: "button", class: "button ghost", text: S.t("lang.confirm_keep"),
          onclick: closeLanguageModal,
        })
      )
    );
    languageModal = S.el("div", {
      class: "modal hidden", role: "dialog", "aria-modal": "true",
    }, card);
    languageModal.addEventListener("mousedown", function (event) {
      if (event.target === languageModal) closeLanguageModal();
    });
    document.body.appendChild(languageModal);
  }

  function openLanguageModal() {
    buildLanguageModal();
    if (languageModalSelect) languageModalSelect.value = "";
    languageModal.classList.remove("hidden");
  }

  function closeLanguageModal() {
    if (languageModal) languageModal.classList.add("hidden");
  }

  if (languageInput) {
    // Nur bei der automatischen Erkennung nachfragen – feste Sprache nie blockieren.
    languageInput.addEventListener("change", function () {
      if (String(languageInput.value).indexOf("auto:") === 0) openLanguageModal();
    });
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && languageModal && !languageModal.classList.contains("hidden")) {
      closeLanguageModal();
    }
  });

  function setFile(file) {
    if (!file) return;
    fileLabel.textContent = file.name + " (" + Math.round(file.size / 1024) + " kB)";
  }

  // Erweiterte STT-Vorgabe (Debug/Test): nur explizit gewählte Werte senden.
  // Alle Regler stehen auf „auto“ – dann entscheidet der Server.
  function collectStt() {
    const value = function (id) {
      const element = document.getElementById(id);
      return element ? element.value : "auto";
    };
    const stt = {};
    const quality = value("stt-quality");
    if (quality && quality !== "auto") stt.quality = quality;
    const model = value("stt-model");
    if (model && model !== "auto") stt.model = model;
    const device = value("stt-device");
    if (device && device !== "auto") stt.device = device;
    const compute = value("stt-compute");
    if (compute && compute !== "auto") stt.compute_type = compute;
    const beam = value("stt-beam");
    if (beam && beam !== "auto") stt.beam_size = Number(beam);
    const words = value("stt-words");
    if (words === "true") stt.word_timestamps = true;
    else if (words === "false") stt.word_timestamps = false;
    const parallel = document.getElementById("stt-parallel");
    if (parallel && parallel.checked) stt.parallel_tracks = true;
    const refine = document.getElementById("stt-refine");
    if (refine && refine.checked) stt.refine = true;
    // Ein Häkchen „KI-Nachbearbeitung“ steuert Text-Korrektur UND Sprecher-Nachbearbeitung.
    const postprocess = document.getElementById("stt-postprocess");
    if (postprocess) {
      stt.postprocess = postprocess.checked;
      stt.postprocess_speakers = postprocess.checked;
    }
    const postprocessProvider = value("stt-postprocess-provider");
    if (postprocessProvider) stt.postprocess_provider = postprocessProvider;
    const postprocessModel = value("stt-postprocess-model");
    if (postprocessModel) stt.postprocess_model = postprocessModel;
    const postprocessConfidence = value("stt-postprocess-confidence");
    if (postprocessConfidence !== "" && postprocessConfidence != null) {
      const number = Number(postprocessConfidence);
      if (!Number.isNaN(number)) stt.postprocess_min_confidence = number;
    }
    return stt;
  }

  // Modellliste/Defaults aus dem Katalog anzeigen (Hardware, installierte Modelle).
  async function loadSttCatalog() {
    const hint = document.getElementById("stt-catalog-hint");
    if (!hint) return;
    try {
      const data = await S.api("/api/stt/options");
      const parts = [data.cuda_available ? S.t("stt.cuda_yes") : S.t("stt.cuda_no")];
      if (data.default_label) parts.push(S.t("stt.effective") + ": " + data.default_label);
      if ((data.installed_models || []).length) {
        parts.push(S.t("stt.installed") + ": " + data.installed_models.join(", "));
      }
      hint.textContent = parts.join(" · ");
    } catch (error) {
      /* Katalog ist optional */
    }
  }

  // Auswertungs-Vorlagen in die Combobox füllen (leer = keine Auswertung).
  async function loadAnalysisTemplates() {
    const select = document.getElementById("analysis-template");
    if (!select) return;
    try {
      const data = await S.api("/api/prompts");
      (data.prompts || []).forEach(function (prompt) {
        select.appendChild(S.el("option", { value: prompt.key, text: prompt.title || prompt.key }));
      });
    } catch (error) {
      /* Auswahl ist optional */
    }
  }

  // Modell/Provider für die KI-Nachbearbeitung (Debug) aus den geladenen Modellen.
  function fillPostprocessModels(providerSelect, modelSelect, providers, providerName, selected) {
    modelSelect.replaceChildren(
      S.el("option", { value: "", text: S.t("stt.postprocess_standard") })
    );
    const provider = providers.find(function (item) { return item.name === providerName; });
    ((provider && provider.models) || []).forEach(function (model) {
      modelSelect.appendChild(S.el("option", {
        value: model.id,
        text: model.id + (model.installed === false ? " · " + S.t("settings.suggestion_not_installed") : ""),
      }));
    });
    if (selected && !Array.from(modelSelect.options).some(function (o) { return o.value === selected; })) {
      modelSelect.appendChild(S.el("option", { value: selected, text: selected }));
    }
    modelSelect.value = selected || "";
  }

  async function loadPostprocessModels() {
    const providerSelect = document.getElementById("stt-postprocess-provider");
    const modelSelect = document.getElementById("stt-postprocess-model");
    if (!providerSelect || !modelSelect) return;
    try {
      const data = await S.api("/api/llm/providers");
      const providers = data.providers || [];
      providerSelect.replaceChildren(
        S.el("option", { value: "", text: S.t("stt.postprocess_standard") })
      );
      providers.forEach(function (provider) {
        providerSelect.appendChild(S.el("option", {
          value: provider.name,
          text: provider.name + " (" + provider.type + ")"
            + (provider.available ? "" : " – " + S.t("settings.offline")),
        }));
      });
      const preferred = data.default_provider || "";
      providerSelect.value = preferred;
      fillPostprocessModels(providerSelect, modelSelect, providers, preferred, "");
      providerSelect.addEventListener("change", function () {
        fillPostprocessModels(providerSelect, modelSelect, providers, providerSelect.value, "");
      });
    } catch (error) {
      /* Auswahl ist optional */
    }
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
      language_mode: meta.languageMode,
      speakers: meta.speakers,
      analyze_template: meta.analyzeTemplate || "",
      stt: meta.stt || {},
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
    const parsed = parseLanguage(languageInput ? languageInput.value : "auto:single");
    const analyzeSelect = document.getElementById("analysis-template");
    const analyzeTemplate = analyzeSelect ? analyzeSelect.value : "";
    const speakers = Math.max(0, Number(document.getElementById("speakers-input").value || 0) || 0);
    const stt = collectStt();
    uploadButton.disabled = true;
    uploadButton.textContent = S.t("index.uploading");
    const setProgress = function (fraction) {
      uploadButton.textContent = S.t("index.uploading") + " " + Math.round(fraction * 100) + " %";
    };
    try {
      let detail;
      if (file.size >= 20 * 1024 * 1024) {
        detail = await uploadResumable(
          file,
          {
            title: title, language: parsed.language, languageMode: parsed.mode,
            speakers: speakers, analyzeTemplate: analyzeTemplate, stt: stt,
          },
          setProgress
        );
      } else {
        const data = new FormData();
        data.append("file", file);
        data.append("title", title);
        data.append("language", parsed.language);
        data.append("language_mode", parsed.mode);
        data.append("analyze_template", analyzeTemplate);
        data.append("speakers", String(speakers));
        data.append("stt_options", JSON.stringify(stt));
        detail = await uploadFormData(data, setProgress);
      }
      S.toast(S.t("index.upload_ok"), "ok");
      window.location.href = "/sessions/" + (detail.session ? detail.session.id : "");
    } catch (error) {
      S.toast(error.message, "error");
      uploadButton.disabled = false;
      uploadButton.textContent = S.t("index.upload_button");
    }
  });

  function statusBadge(session) {
    return S.el("span", { class: S.badgeClass(session.status), text: S.statusLabel(session.status) });
  }

  function starButton(session) {
    const active = !!session.favorite;
    return S.el("button", {
      class: "star-button" + (active ? " active" : ""),
      type: "button",
      title: active ? S.t("index.fav_remove") : S.t("index.fav_add"),
      text: active ? "★" : "☆",
      onclick: async function (event) {
        event.stopPropagation();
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
      wrap.appendChild(S.el("span", { class: "tag", title: tag.label, text: tag.label }));
    });
    return wrap;
  }

  // Laufende Aufnahmen (vom nativen Client) – auf der Übersicht sichtbar.
  function renderActive(items) {
    const counter = document.getElementById("active-count");
    const active = items.filter(function (session) { return session.status === "capturing"; });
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

  // --- Datei-Baum (Ordner + Aufnahmen) -------------------------------------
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

  function sessionsByFolder() {
    const known = new Set(folders.map(function (folder) { return folder.id; }));
    const map = new Map();
    sessions.forEach(function (session) {
      const key = session.folder_id && known.has(session.folder_id) ? session.folder_id : "";
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(session);
    });
    return map;
  }

  // Alle Aufnahmen eines Ordners inklusive Unterordner.
  function folderSessionIds(folderId, map, byFolder) {
    let ids = (byFolder.get(folderId) || []).map(function (session) { return session.id; });
    (map.get(folderId) || []).forEach(function (child) {
      ids = ids.concat(folderSessionIds(child.id, map, byFolder));
    });
    return ids;
  }

  function indent(node, depth) {
    node.style.paddingLeft = (8 + depth * 16) + "px";
    return node;
  }

  function isFilterActive() {
    return Boolean(
      (filterQ && filterQ.value.trim())
      || (filterFrom && filterFrom.value)
      || (filterTo && filterTo.value)
      || (filterTag && filterTag.value)
      || (filterFav && filterFav.checked)
    );
  }

  function makeDropTarget(row, folderId) {
    row.addEventListener("dragover", function (event) {
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      row.classList.add("drop-target");
    });
    row.addEventListener("dragleave", function () { row.classList.remove("drop-target"); });
    row.addEventListener("drop", function (event) {
      event.preventDefault();
      row.classList.remove("drop-target");
      const dragged = event.dataTransfer ? event.dataTransfer.getData("text/plain") : dragSessionId;
      moveToFolder(dragged, folderId);
    });
  }

  function sessionNode(session, depth) {
    const row = S.el("div", { class: "tree-row session-row", draggable: "true" });
    indent(row, depth);
    const check = S.el("input", {
      type: "checkbox", title: S.t("index.select_all"),
      checked: selected.has(session.id) ? "checked" : null,
    });
    check.addEventListener("change", function () {
      if (check.checked) selected.add(session.id); else selected.delete(session.id);
      updateBatchCount();
    });
    row.appendChild(check);
    row.appendChild(starButton(session));
    row.appendChild(S.el("a", {
      class: "tree-label", href: "/sessions/" + session.id,
      text: session.title || S.t("index.untitled"),
    }));
    row.appendChild(statusBadge(session));
    if (S.isActive(session.status)) {
      row.appendChild(S.el("span", { class: "muted tree-meta", text: Number(session.progress || 0) + " %" }));
    }
    row.appendChild(S.el("span", { class: "muted tree-meta", text: S.formatDuration(session.duration_ms) }));
    row.appendChild(S.el("span", {
      class: "muted tree-meta", text: (session.created_at || "").replace("T", " ").slice(0, 16),
    }));
    row.appendChild(S.el("span", { class: "tree-actions" },
      S.el("button", {
        class: "button ghost", type: "button", text: S.t("common.open"),
        onclick: function () { window.location.href = "/sessions/" + session.id; },
      }),
      S.el("button", {
        class: "button ghost", type: "button", text: S.t("common.rename"),
        onclick: function () { renameSession(session); },
      }),
      S.el("button", {
        class: "button danger", type: "button", text: S.t("common.delete"),
        onclick: function () { deleteSession(session); },
      })
    ));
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
    return row;
  }

  function folderSelectAll(check, ids) {
    const count = ids.filter(function (id) { return selected.has(id); }).length;
    check.checked = ids.length > 0 && count === ids.length;
    check.indeterminate = count > 0 && count < ids.length;
    check.addEventListener("click", function (event) { event.stopPropagation(); });
    check.addEventListener("change", function (event) {
      event.stopPropagation();
      ids.forEach(function (id) {
        if (check.checked) selected.add(id); else selected.delete(id);
      });
      renderTree();
      updateBatchCount();
    });
    return check;
  }

  function folderNode(folder, depth, map, byFolder, force) {
    const collapseKey = "folder:" + folder.id;
    const open = force || !S.getCollapse(collapseKey);
    const wrap = S.el("div", { class: "tree-node" });
    const row = S.el("div", {
      class: "tree-row folder-row" + (selectedFolder === folder.id ? " selected" : ""),
    });
    indent(row, depth);
    row.appendChild(S.el("button", {
      type: "button", class: "tree-toggle",
      title: open ? S.t("index.collapse", "Zuklappen") : S.t("index.expand", "Aufklappen"),
      text: open ? "\u25be" : "\u25b8",
      onclick: function (event) {
        event.stopPropagation();
        S.setCollapse(collapseKey, open);
        renderTree();
      },
    }));
    const ids = folderSessionIds(folder.id, map, byFolder);
    row.appendChild(folderSelectAll(S.el("input", { type: "checkbox", title: S.t("index.select_all") }), ids));
    row.appendChild(S.el("span", { class: "tree-icon", text: "\ud83d\udcc1" }));
    row.appendChild(S.el("span", { class: "tree-label", text: folder.name || "" }));
    row.appendChild(S.el("span", {
      class: "muted tree-count", text: ids.length ? String(ids.length) : "",
    }));
    row.addEventListener("click", function () {
      selectedFolder = selectedFolder === folder.id ? "" : folder.id;
      updateFolderHint();
      renderTree();
    });
    makeDropTarget(row, folder.id);
    wrap.appendChild(row);

    if (open) {
      const children = S.el("div", { class: "tree-children" });
      (map.get(folder.id) || []).forEach(function (child) {
        children.appendChild(folderNode(child, depth + 1, map, byFolder, force));
      });
      (byFolder.get(folder.id) || []).forEach(function (session) {
        children.appendChild(sessionNode(session, depth + 1));
      });
      wrap.appendChild(children);
    }
    return wrap;
  }

  function rootNode(items, force) {
    const collapseKey = "folder:root";
    const open = force || !S.getCollapse(collapseKey);
    const wrap = S.el("div", { class: "tree-node" });
    const row = S.el("div", { class: "tree-row folder-row" });
    indent(row, 0);
    row.appendChild(S.el("button", {
      type: "button", class: "tree-toggle",
      title: open ? S.t("index.collapse", "Zuklappen") : S.t("index.expand", "Aufklappen"),
      text: open ? "\u25be" : "\u25b8",
      onclick: function (event) {
        event.stopPropagation();
        S.setCollapse(collapseKey, open);
        renderTree();
      },
    }));
    const ids = items.map(function (session) { return session.id; });
    row.appendChild(folderSelectAll(S.el("input", { type: "checkbox", title: S.t("index.select_all") }), ids));
    row.appendChild(S.el("span", { class: "tree-icon", text: "\ud83d\uddc2\ufe0f" }));
    row.appendChild(S.el("span", { class: "tree-label", text: S.t("index.folder_unfiled", "Ohne Ordner") }));
    row.appendChild(S.el("span", { class: "muted tree-count", text: ids.length ? String(ids.length) : "" }));
    makeDropTarget(row, "");
    wrap.appendChild(row);
    if (open) {
      const children = S.el("div", { class: "tree-children" });
      items.forEach(function (session) { children.appendChild(sessionNode(session, 1)); });
      wrap.appendChild(children);
    }
    return wrap;
  }

  // Schnellzugriff außerhalb des Baums: die zuletzt erstellten Aufnahmen,
  // damit eine Aufnahme auch ohne Ordner-Suche sofort gefunden wird.
  function folderNames() {
    const map = new Map();
    folders.forEach(function (folder) { map.set(folder.id, folder.name || ""); });
    return map;
  }

  function renderLatest() {
    if (!latestList) return;
    latestList.replaceChildren();
    const recent = sessions.slice().sort(function (a, b) {
      return String(b.created_at || "").localeCompare(String(a.created_at || ""));
    }).slice(0, LATEST_COUNT);
    if (!recent.length) {
      latestList.appendChild(S.el("p", { class: "muted", text: S.t("index.latest_none") }));
      return;
    }
    const names = folderNames();
    recent.forEach(function (session) {
      const row = S.el("div", { class: "tree-row session-row latest-row" });
      row.appendChild(starButton(session));
      row.appendChild(S.el("a", {
        class: "tree-label", href: "/sessions/" + session.id,
        text: session.title || S.t("index.untitled"),
      }));
      row.appendChild(statusBadge(session));
      row.appendChild(S.el("span", { class: "muted tree-meta", text: S.formatDuration(session.duration_ms) }));
      row.appendChild(S.el("span", {
        class: "muted tree-meta", text: (session.created_at || "").replace("T", " ").slice(0, 16),
      }));
      const folderName = session.folder_id ? names.get(session.folder_id) : "";
      if (folderName) {
        row.appendChild(S.el("span", { class: "muted tree-meta", text: "\ud83d\udcc1 " + folderName }));
      }
      latestList.appendChild(row);
    });
  }

  function renderTree() {
    if (!fileTree) return;
    fileTree.replaceChildren();
    const map = foldersByParent();
    const byFolder = sessionsByFolder();
    const force = isFilterActive();
    const roots = map.get("") || [];
    const rootSessions = byFolder.get("") || [];
    if (filterCount) filterCount.textContent = sessions.length + " " + S.t("index.count_unit");
    if (!roots.length && !rootSessions.length) {
      fileTree.appendChild(S.el("p", { class: "muted", text: S.t("index.no_match") }));
      return;
    }
    roots.forEach(function (folder) {
      fileTree.appendChild(folderNode(folder, 0, map, byFolder, force));
    });
    fileTree.appendChild(rootNode(rootSessions, force));
  }

  function populateMoveTargets() {
    if (!batchMoveTarget) return;
    const previous = batchMoveTarget.value;
    batchMoveTarget.replaceChildren();
    batchMoveTarget.appendChild(S.el("option", { value: "", text: S.t("index.folder_unfiled", "Ohne Ordner") }));
    const map = foldersByParent();
    function walk(parentKey, depth) {
      (map.get(parentKey) || []).forEach(function (folder) {
        batchMoveTarget.appendChild(S.el("option", {
          value: folder.id,
          text: "\u00a0\u00a0".repeat(depth) + (folder.name || ""),
        }));
        walk(folder.id, depth + 1);
      });
    }
    walk("", 0);
    if (previous) batchMoveTarget.value = previous;
  }

  async function loadFolders() {
    try {
      const data = await S.api("/api/folders");
      folders = data.folders || [];
    } catch (error) {
      folders = [];
    }
    // Gelöschte/umbenannte Ordner aus der Auswahl entfernen.
    if (selectedFolder && !folders.some(function (folder) { return folder.id === selectedFolder; })) {
      selectedFolder = "";
    }
    populateMoveTargets();
    updateFolderHint();
  }

  async function reloadAll() {
    await loadFolders();
    await load();
  }

  async function load() {
    if (pollTimer) { window.clearTimeout(pollTimer); pollTimer = null; }
    try {
      const data = await S.api("/api/sessions" + currentQuery());
      sessions = data.sessions || [];
      renderActive(sessions);
      renderTree();
      renderLatest();
      updateBatchCount();
      const active = sessions.some(function (session) { return S.isActive(session.status); });
      if (active) pollTimer = window.setTimeout(load, 1500);
    } catch (error) {
      fileTree.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
      if (activeTable) {
        activeTable.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
      }
    }
  }

  async function renameSession(session) {
    const next = window.prompt(S.t("index.rename_prompt"), session.title || "");
    if (next === null || !next.trim() || next.trim() === session.title) return;
    try {
      await S.jsonPost("/api/sessions/" + session.id, { title: next.trim() }, "PATCH");
      S.toast(S.t("index.renamed"), "ok");
      await reloadAll();
    } catch (error) { S.toast(error.message, "error"); }
  }

  async function deleteSession(session) {
    if (!window.confirm(S.t("index.confirm_delete"))) return;
    try {
      await S.api("/api/sessions/" + session.id, { method: "DELETE" });
      S.toast(S.t("index.deleted"), "ok");
      load();
    } catch (error) { S.toast(error.message, "error"); }
  }

  function updateFolderHint() {
    if (!folderHint) return;
    if (!selectedFolder) { folderHint.textContent = S.t("index.tree_hint", "Ordner auf-/zuklappen. Aufnahmen auswählen oder zum Verschieben auf einen Ordner ziehen."); }
    else {
      const folder = folders.find(function (item) { return item.id === selectedFolder; });
      folderHint.textContent = S.t("index.folder_selected", "Ordner ausgewählt: {name}").replace("{name}", folder ? folder.name : "");
    }
    updateActionState();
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
    const parentId = selectedFolder && selectedFolder !== "root" ? selectedFolder : null;
    const name = window.prompt(S.t("index.folder_new_prompt"), "");
    if (name === null || !name.trim()) return;
    try {
      const data = await S.jsonPost("/api/folders", { name: name.trim(), parent_id: parentId });
      if (data && data.folder) {
        S.setCollapse("folder:" + data.folder.id, false);
        selectedFolder = data.folder.id;
      }
      S.toast(S.t("index.folder_created"), "ok");
      await reloadAll();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function renameFolder() {
    if (!selectedFolder) {
      S.toast(S.t("index.folder_select_hint"), "error");
      return;
    }
    const folder = folders.find(function (item) { return item.id === selectedFolder; });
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
    if (!selectedFolder) {
      S.toast(S.t("index.folder_select_hint"), "error");
      return;
    }
    if (!window.confirm(S.t("index.folder_confirm_delete"))) return;
    try {
      await S.api("/api/folders/" + encodeURIComponent(selectedFolder), { method: "DELETE" });
      selectedFolder = "";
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
    const text = params.toString();
    return text ? "?" + text : "";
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

  const refreshButton = document.getElementById("refresh-button");
  if (refreshButton) refreshButton.addEventListener("click", reloadAll);

  const folderNewButton = document.getElementById("folder-new");
  const actionRenameButton = document.getElementById("action-rename");
  const actionDeleteButton = document.getElementById("action-delete");
  if (folderNewButton) folderNewButton.addEventListener("click", createFolder);
  if (actionRenameButton) actionRenameButton.addEventListener("click", function () {
    // Kontext: Ordner umbenennen, wenn ein Ordner die aktive Auswahl ist,
    // sonst die eine markierte Aufnahme.
    if (selectedFolder && selected.size === 0) { renameFolder(); return; }
    const ids = Array.from(selected);
    if (ids.length === 1) {
      const found = sessions.find(function (item) { return item.id === ids[0]; });
      if (found) renameSession(found);
    }
  });
  if (actionDeleteButton) actionDeleteButton.addEventListener("click", function () {
    // Eine Löschen-Aktion: markierte Aufnahmen haben Vorrang, sonst der Ordner.
    if (selected.size) {
      if (!window.confirm(S.t("index.confirm_batch_delete"))) return;
      runBatch("/api/batch/delete", {}, function (data) {
        return data.deleted.length + " " + S.t("index.batch_deleted");
      });
      return;
    }
    deleteFolder();
  });

  function updateBatchCount() {
    if (batchCount) batchCount.textContent = selected.size + " " + S.t("index.selected");
    updateActionState();
  }

  // Eine Leiste: nur die zum aktuellen Kontext (Ordner bzw. Aufnahmen) passenden
  // Aktionen sind aktiv, alles andere bleibt sichtbar aber deaktiviert.
  function updateActionState() {
    const hasSessions = selected.size > 0;
    const folderMode = !!selectedFolder && !hasSessions;
    const oneSession = selected.size === 1;
    function setDisabled(id, disabled) {
      const element = document.getElementById(id);
      if (element) element.disabled = disabled;
    }
    setDisabled("action-rename", !(folderMode || oneSession));
    setDisabled("action-delete", !(folderMode || hasSessions));
    setDisabled("batch-select-all", sessions.length === 0);
    setDisabled("batch-move", !hasSessions);
    setDisabled("batch-move-target", !hasSessions);
    setDisabled("batch-reprocess", !hasSessions);
    setDisabled("batch-analyze", !hasSessions);
    setDisabled("batch-export", !hasSessions);
    const renameBtn = document.getElementById("action-rename");
    if (renameBtn) {
      renameBtn.title = folderMode
        ? S.t("index.rename_folder_title")
        : S.t("index.rename_session_title");
    }
    const deleteBtn = document.getElementById("action-delete");
    if (deleteBtn) {
      deleteBtn.title = folderMode
        ? S.t("index.delete_folder_title")
        : S.t("index.delete_sessions_title");
    }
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

  async function exportZip() {
    const ids = Array.from(selected);
    if (!ids.length) { S.toast(S.t("index.no_selected"), "error"); return; }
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
    const selectAll = document.getElementById("batch-select-all");
    if (selectAll) selectAll.addEventListener("click", function () {
      sessions.forEach(function (session) { selected.add(session.id); });
      renderTree();
      updateBatchCount();
    });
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
  loadSttCatalog();
  loadPostprocessModels();
  loadAnalysisTemplates();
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

  function csrfHeader() {
    const match = document.cookie.match(/(?:^|;\s*)smemo_csrf=([^;]+)/);
    return match ? { "X-CSRF-Token": decodeURIComponent(match[1]) } : {};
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

  if (sysBox) sysBox.addEventListener("change", function () {
    hintEl.textContent = sysBox.checked
      ? S.t("index.rec_sys_hint", "Systemsound: beim Teilen „Audio teilen“ anhaken (Chrome/Edge, Desktop).")
      : "";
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

  // Systemsound: getDisplayMedia liefert (in Chromium) zusätzlich den Ton, wenn
  // beim Teilen „Audio teilen" angehakt wird. Der Aufruf MUSS aus der
  // Nutzer-Geste (Klick) heraus erfolgen – deshalb vor dem Mikrofon anfragen.
  async function grabSystemAudio(audioCtx, destination) {
    const display = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: true });
    const audioTracks = display.getAudioTracks();
    if (!audioTracks.length) {
      display.getTracks().forEach(function (track) { track.stop(); });
      return null;
    }
    streams.push(display);
    const source = audioCtx.createMediaStreamSource(new MediaStream(audioTracks));
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 512;
    source.connect(analyser);
    source.connect(destination);
    analysers.sys = analyser;
    hintEl.textContent = S.t("index.rec_sys_active", "Systemsound aktiv.");
    return display;
  }

  async function start() {
    try {
      statusEl.textContent = "";
      streams = [];
      analysers = {};
      audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      const destination = audioCtx.createMediaStreamDestination();
      if (!micBox.checked && !sysBox.checked) { statusEl.textContent = S.t("index.choose_source"); return; }

      // Zuerst den Systemsound anfragen (braucht die Klick-Geste), dann das Mikrofon.
      if (sysBox.checked) {
        try {
          const display = await grabSystemAudio(audioCtx, destination);
          if (!display) hintEl.textContent = S.t("index.sys_only");
        } catch (error) {
          hintEl.textContent = S.t("index.sys_denied");
        }
      }
      if (micBox.checked) {
        let mic;
        try {
          mic = await navigator.mediaDevices.getUserMedia({ audio: true });
        } catch (error) {
          hintEl.textContent = S.t("index.mic_not_allowed");
          if (!Object.keys(analysers).length) { statusEl.textContent = ""; return; }
          mic = null;
        }
        if (mic) {
          streams.push(mic);
          const source = audioCtx.createMediaStreamSource(mic);
          const analyser = audioCtx.createAnalyser();
          analyser.fftSize = 512;
          source.connect(analyser);
          source.connect(destination);
          analysers.mic = analyser;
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
