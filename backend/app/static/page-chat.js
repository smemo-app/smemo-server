/* Chat: Chat-Liste, Verlauf, Modellwahl, Anhänge und Skills. CSP-konform. */
(function () {
  "use strict";

  const S = window.Smemo;

  const state = {
    chats: [],
    current: null,
    providers: [],
    capabilityLabels: {},
    skills: [],
    pending: [],
    search: "",
    searchTimer: null,
    busy: false,
    renderQueued: false,
    streamAbort: null,
    // Kontext-Auswahl (Aufnahmen): Quelle, Ordner und „letzte N“-Grenze.
    contextData: null,
    contextFolders: [],
    contextLimit: 5,
    contextChecked: null,
    // Skill-Verwaltung (Modal).
    editingSkillKey: "",
    skillsAdmin: false,
  };

  function $(id) {
    return document.getElementById(id);
  }

  const els = {};

  document.addEventListener("DOMContentLoaded", init);

  function init() {
    els.root = $("chat-root");
    if (!els.root) return;
    els.list = $("chat-list");
    els.listEmpty = $("chat-list-empty");
    els.search = $("chat-search");
    els.favOnly = $("chat-fav-only");
    els.newButton = $("chat-new");
    els.placeholder = $("chat-placeholder");
    els.view = $("chat-view");
    els.title = $("chat-title");
    els.meta = $("chat-meta");
    els.deleteButton = $("chat-delete");
    els.messages = $("chat-messages");
    els.pending = $("chat-pending");
    els.input = $("chat-input");
    els.file = $("chat-file");
    els.attach = $("chat-attach");
    els.send = $("chat-send");
    els.model = $("chat-model");
    els.caps = $("chat-caps");
    els.skills = $("chat-skills");
    els.error = $("chat-error");
    els.context = $("chat-context");
    els.contextPicker = $("chat-context-picker");
    els.skillsOpen = $("chat-skills-open");
    els.skillsModal = $("skills-modal");
    els.skillsClose = $("skills-close");
    els.skillsForm = $("skills-form");
    els.skillList = $("skill-list");
    els.skillKey = $("skill-key");
    els.skillTitle = $("skill-title");
    els.skillDesc = $("skill-description");
    els.skillInstr = $("skill-instruction");
    els.skillGlobalWrap = $("skill-global-wrap");
    els.skillGlobal = $("skill-global");
    els.skillSubmit = $("skill-submit");
    els.skillCancel = $("skill-cancel");
    els.skillHint = $("skill-hint");

    bindEvents();
    loadModels()
      .then(loadSkills)
      .then(loadChats)
      .then(function () {
        const wanted = new URLSearchParams(window.location.search).get("chat");
        if (wanted && state.chats.some(function (chat) { return chat.id === wanted; })) {
          return selectChat(wanted);
        }
        return undefined;
      })
      .catch(function (error) {
        showError(error);
      });
  }

  function bindEvents() {
    els.newButton.addEventListener("click", createChat);
    if (els.skillsOpen) els.skillsOpen.addEventListener("click", openSkills);
    if (els.skillsClose) els.skillsClose.addEventListener("click", closeSkills);
    if (els.skillsModal) {
      els.skillsModal.addEventListener("click", function (event) {
        if (event.target === els.skillsModal) closeSkills();
      });
    }
    if (els.skillsForm) els.skillsForm.addEventListener("submit", submitSkill);
    if (els.skillCancel) els.skillCancel.addEventListener("click", resetSkillForm);
    const optionsToggle = $("chat-options-toggle");
    if (optionsToggle) optionsToggle.addEventListener("click", function () {
      const box = $("chat-options");
      if (!box) return;
      const hidden = box.classList.toggle("hidden");
      optionsToggle.textContent = hidden ? "\u25b8" : "\u25be";
      optionsToggle.setAttribute("aria-expanded", hidden ? "false" : "true");
    });
    els.search.addEventListener("input", function () {
      state.search = els.search.value.trim();
      if (state.searchTimer) window.clearTimeout(state.searchTimer);
      state.searchTimer = window.setTimeout(loadChats, 250);
    });
    els.favOnly.addEventListener("change", loadChats);
    els.deleteButton.addEventListener("click", deleteChat);
    els.title.addEventListener("change", renameChat);
    els.model.addEventListener("change", onModelChange);
    els.attach.addEventListener("click", function () {
      els.file.click();
    });
    els.file.addEventListener("change", function () {
      const file = els.file.files && els.file.files[0];
      els.file.value = "";
      if (file) uploadAttachment(file);
    });
    els.send.addEventListener("click", send);
    els.input.addEventListener("keydown", function (event) {
      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
        event.preventDefault();
        send();
      }
    });
    els.input.addEventListener("input", function () {
      els.input.style.height = "auto";
      els.input.style.height = Math.min(180, els.input.scrollHeight) + "px";
    });
  }

  // --- Daten laden ----------------------------------------------------------
  async function loadModels() {
    const data = await S.api("/api/chat/models");
    state.providers = data.providers || [];
    state.capabilityLabels = data.capability_labels || {};
    renderModelSelect();
  }

  async function loadSkills() {
    const data = await S.api("/api/chat/skills");
    state.skills = data.skills || [];
    renderSkills();
  }

  async function loadChats() {
    const params = new URLSearchParams();
    if (state.search) params.set("search", state.search);
    if (els.favOnly && els.favOnly.checked) params.set("favorite", "1");
    const query = params.toString() ? "?" + params.toString() : "";
    const data = await S.api("/api/chats" + query);
    state.chats = data.chats || [];
    renderChatList();
  }

  async function toggleFavorite(chat) {
    try {
      await S.jsonPost("/api/chats/" + encodeURIComponent(chat.id), { favorite: !chat.favorite }, "PATCH");
      chat.favorite = !chat.favorite;
      renderChatList();
      if (state.current && state.current.id === chat.id) state.current.favorite = chat.favorite;
    } catch (error) { showError(error); }
  }

  function tagChips(tags) {
    const wrap = S.el("span", { class: "tag-chips" });
    (tags || []).forEach(function (tag) {
      wrap.append(S.el("span", { class: "tag", text: tag.label }));
    });
    return wrap;
  }

  // --- Chat-Liste -----------------------------------------------------------
  function renderChatList() {
    els.list.replaceChildren();
    els.listEmpty.classList.toggle("hidden", state.chats.length > 0);
    state.chats.forEach(function (chat) {
      const head = S.el("span", { class: "row", style: "gap:6px" },
        S.el("button", {
          type: "button", class: "star-button" + (chat.favorite ? " active" : ""),
          title: chat.favorite ? S.t("index.fav_remove") : S.t("index.fav_add"),
          text: chat.favorite ? "★" : "☆",
          onClick: function (event) {
            event.stopPropagation();
            toggleFavorite(chat);
          },
        }),
        S.el("span", { class: "chat-list-title", text: chat.title || "Neuer Chat" })
      );
      const item = S.el(
        "li",
        {
          class: "chat-list-item" + (state.current && state.current.id === chat.id ? " active" : ""),
          onClick: function () {
            selectChat(chat.id);
          },
        },
        head,
        S.el("span", { class: "chat-list-preview", text: chat.preview || S.t("chat.no_message") }),
        (chat.tags && chat.tags.length) ? tagChips(chat.tags) : null,
        S.el("span", {
          class: "chat-list-count muted",
          text: chat.message_count ? chat.message_count + " Nachr." : "",
        })
      );
      els.list.append(item);
    });
  }

  async function createChat() {
    try {
      clearError();
      const payload = {
        title: "",
        provider: state.current ? state.current.provider : "",
        model: state.current ? state.current.model : "",
      };
      const data = await S.jsonPost("/api/chats", payload);
      await loadChats();
      await selectChat(data.chat.id);
      els.input.focus();
    } catch (error) {
      showError(error);
    }
  }

  async function deleteChat() {
    if (!state.current) return;
    if (!window.confirm(S.t("chat.confirm_delete"))) return;
    try {
      stopStream();
      await S.api("/api/chats/" + encodeURIComponent(state.current.id), { method: "DELETE" });
      state.current = null;
      state.pending = [];
      els.view.classList.add("hidden");
      els.placeholder.classList.remove("hidden");
      await loadChats();
    } catch (error) {
      showError(error);
    }
  }

  async function renameChat() {
    if (!state.current) return;
    const title = els.title.value.trim();
    if (title === state.current.title) return;
    try {
      const data = await S.jsonPost(
        "/api/chats/" + encodeURIComponent(state.current.id),
        { title: title },
        "PATCH"
      );
      state.current = data.chat;
      await loadChats();
      renderChatMeta();
    } catch (error) {
      showError(error);
    }
  }

  async function selectChat(chatId) {
    try {
      clearError();
      stopStream();
      state.pending = [];
      renderPending();
      const data = await S.api("/api/chats/" + encodeURIComponent(chatId));
      state.current = data.chat;
      state.messages = data.messages || [];
      renderChat();
      renderChatList();
      resumeStreaming();
    } catch (error) {
      showError(error);
    }
  }

  // --- Aktueller Chat -------------------------------------------------------
  function renderChat() {
    if (!state.current) return;
    els.placeholder.classList.add("hidden");
    els.view.classList.remove("hidden");
    els.title.value = state.current.title || "";
    renderChatMeta();
    renderContext();
    syncComposer();
    renderMessages();
  }

  function renderChatMeta() {
    if (!state.current) return;
    const count = state.messages.length;
    els.meta.textContent =
      count + " " + (count === 1 ? S.t("chat.message_singular") : S.t("chat.message_plural")) + " · " + S.t("chat.encrypted");
  }

  // --- Kontext aus Aufnahmen (Plan 03) -------------------------------------
  function renderContext() {
    if (!els.context) return;
    els.context.replaceChildren();
    if (!state.current) return;
    const ids = state.current.context_session_ids || [];
    els.context.append(
      S.el("button", {
        type: "button", class: "button ghost", text: S.t("chat.context_choose"),
        onClick: toggleContextPicker,
      })
    );
    if (ids.length) {
      els.context.append(
        S.el("span", { class: "muted", text: S.t("chat.context_count").replace("{count}", ids.length) })
      );
      els.context.append(
        S.el("button", {
          type: "button", class: "button danger", text: S.t("chat.context_clear"),
          onClick: clearContext,
        })
      );
    }
  }

  async function clearContext() {
    if (!state.current) return;
    if (!window.confirm(S.t("chat.confirm_context_remove"))) return;
    try {
      const data = await S.jsonPost(
        "/api/chats/" + encodeURIComponent(state.current.id),
        { context_session_ids: [] },
        "PATCH"
      );
      state.current = data.chat;
      if (els.contextPicker) els.contextPicker.classList.add("hidden");
      renderContext();
    } catch (error) { showError(error); }
  }

  async function toggleContextPicker() {
    if (!els.contextPicker) return;
    if (!els.contextPicker.classList.contains("hidden")) {
      els.contextPicker.classList.add("hidden");
      return;
    }
    try {
      const data = await S.api("/api/rag/sources");
      let folders = [];
      try {
        const folderData = await S.api("/api/folders");
        folders = folderData.folders || [];
      } catch (error) { folders = []; }
      let limit = 5;
      try {
        const me = await S.api("/api/auth/me");
        const user = me && me.user ? me.user : {};
        const parsed = Number(user.context_latest_limit);
        if (Number.isFinite(parsed) && parsed >= 1 && parsed <= 50) limit = parsed;
      } catch (error) { limit = 5; }
      state.contextData = data;
      state.contextFolders = folders;
      state.contextLimit = limit;
      state.contextChecked = null;
      renderContextPicker();
      els.contextPicker.classList.remove("hidden");
    } catch (error) { showError(error); }
  }

  // Aktuell angehakte Quellen (für das erneute Rendern nach Änderung von N).
  function collectContextChecked() {
    const ids = Array.prototype.slice
      .call(els.contextPicker.querySelectorAll("input[type=checkbox]:checked"))
      .map(function (checkbox) { return checkbox.dataset.id; });
    return new Set(ids);
  }

  // Hält doppelt gelistete Quellen (Letzte N + Ordner) synchron.
  function syncContextCheckbox(id, checked) {
    Array.prototype.forEach.call(
      els.contextPicker.querySelectorAll("input[type=checkbox]"),
      function (box) {
        if (box.dataset.id === id) box.checked = checked;
      }
    );
  }

  function contextSourceLabel(source, current, depth) {
    const check = S.el("input", { type: "checkbox", checked: current.has(source.id) ? "checked" : null });
    check.dataset.id = source.id;
    check.addEventListener("change", function (event) {
      syncContextCheckbox(source.id, event.target.checked);
    });
    return S.el("label", {
      class: "inline-check",
      style: "padding-left:" + (depth * 14) + "px",
    }, check, (source.title || source.id) + (source.indexed ? "" : " " + S.t("chat.not_indexed")));
  }

  function appendContextFolder(folder, depth, map, byFolder, current, container) {
    const group = S.el("div", { class: "context-folder" });
    group.append(S.el("div", {
      class: "context-folder-label",
      style: "padding-left:" + (depth * 14) + "px",
      text: folder.name || "",
    }));
    (byFolder.get(folder.id) || []).forEach(function (source) {
      group.append(contextSourceLabel(source, current, depth + 1));
    });
    (map.get(folder.id) || []).forEach(function (child) {
      appendContextFolder(child, depth + 1, map, byFolder, current, group);
    });
    container.append(group);
  }

  function renderContextPicker() {
    if (!els.contextPicker || !state.current) return;
    const data = state.contextData || {};
    const folders = state.contextFolders || [];
    const current = state.contextChecked || new Set(state.current.context_session_ids || []);
    els.contextPicker.replaceChildren();
    if (!data.retrieval) {
      els.contextPicker.append(S.el("p", { class: "muted", text: S.t("chat.fulltext_context") }));
    }
    const sources = data.sources || [];
    if (!sources.length) {
      els.contextPicker.append(S.el("p", { class: "muted", text: S.t("chat.no_recordings") }));
      return;
    }

    // Grenze N (1–50) ändern.
    const limitInput = S.el("input", {
      type: "number", min: "1", max: "50", class: "context-limit-input",
      value: String(state.contextLimit),
    });
    limitInput.addEventListener("change", onContextLimitChange);
    els.contextPicker.append(
      S.el("div", { class: "context-limit-row" },
        S.el("label", { class: "inline-check" }, S.t("chat.context_latest_label"), limitInput))
    );

    // Oben: die N neuesten Aufnahmen (created_at absteigend).
    const sorted = sources.slice().sort(function (a, b) {
      return String(b.created_at || "").localeCompare(String(a.created_at || ""));
    });
    els.contextPicker.append(S.el("div", {
      class: "context-section-title",
      text: S.t("chat.context_latest_title").replace("{count}", state.contextLimit),
    }));
    const latestTree = S.el("div", { class: "context-tree" });
    sorted.slice(0, state.contextLimit).forEach(function (source) {
      latestTree.append(contextSourceLabel(source, current, 0));
    });
    els.contextPicker.append(latestTree);

    // Darunter: Ordnerbaum, danach Aufnahmen ohne Ordner.
    const folderIds = new Set(folders.map(function (folder) { return folder.id; }));
    const map = new Map();
    folders.forEach(function (folder) {
      const key = folder.parent_id || "";
      if (!map.has(key)) map.set(key, []);
      map.get(key).push(folder);
    });
    map.forEach(function (list) {
      list.sort(function (a, b) { return String(a.name || "").localeCompare(String(b.name || "")); });
    });
    const byFolder = new Map();
    const noFolder = [];
    sources.forEach(function (source) {
      const key = source.folder_id || "";
      if (!key || !folderIds.has(key)) { noFolder.push(source); return; }
      if (!byFolder.has(key)) byFolder.set(key, []);
      byFolder.get(key).push(source);
    });

    els.contextPicker.append(S.el("div", { class: "context-section-title", text: S.t("chat.context_folders") }));
    const tree = S.el("div", { class: "context-tree" });
    (map.get("") || []).forEach(function (folder) {
      appendContextFolder(folder, 0, map, byFolder, current, tree);
    });
    els.contextPicker.append(tree);

    if (noFolder.length) {
      els.contextPicker.append(S.el("div", { class: "context-section-title", text: S.t("chat.context_no_folder") }));
      const rootTree = S.el("div", { class: "context-tree" });
      noFolder.forEach(function (source) {
        rootTree.append(contextSourceLabel(source, current, 0));
      });
      els.contextPicker.append(rootTree);
    }

    els.contextPicker.append(
      S.el("button", { type: "button", class: "button primary", text: S.t("chat.apply"), onClick: applyContext })
    );
  }

  async function onContextLimitChange(event) {
    let value = parseInt(event.target.value, 10);
    if (!Number.isFinite(value)) value = state.contextLimit;
    value = Math.max(1, Math.min(50, value));
    event.target.value = String(value);
    const previous = state.contextLimit;
    state.contextLimit = value;
    try {
      await S.jsonPost("/api/auth/preferences", { context_latest_limit: value }, "PATCH");
      S.toast(S.t("chat.context_limit_saved"), "ok");
    } catch (error) {
      // Ohne Benutzerkonto (oder bei Fehlern) mit der bisherigen Grenze weiterarbeiten.
      state.contextLimit = previous;
      S.toast(S.t("chat.context_limit_failed"), "error");
    }
    state.contextChecked = collectContextChecked();
    renderContextPicker();
  }

  async function applyContext() {
    const ids = Array.from(collectContextChecked());
    try {
      const data = await S.jsonPost(
        "/api/chats/" + encodeURIComponent(state.current.id),
        { context_session_ids: ids },
        "PATCH"
      );
      state.current = data.chat;
      state.contextChecked = null;
      els.contextPicker.classList.add("hidden");
      renderContext();
    } catch (error) { showError(error); }
  }

  function syncComposer() {
    if (!state.current) return;
    const provider = state.current.provider || "";
    const model = state.current.model || "";
    const key = provider + "\u0000" + model;
    let matched = false;
    Array.prototype.forEach.call(els.model.options, function (option) {
      if (option.value === key) matched = true;
    });
    els.model.value = matched ? key : els.model.options.length ? els.model.options[0].value : "";
    onModelChange();
    renderSkillChecks();
  }

  function renderMessages() {
    els.messages.replaceChildren();
    if (!state.current) return;
    if (!state.messages.length) {
      els.messages.append(
        S.el("p", { class: "muted chat-messages-empty", text: S.t("chat.no_messages") })
      );
      return;
    }
    state.messages.forEach(function (message) {
      els.messages.append(renderMessage(message));
    });
    els.messages.scrollTop = els.messages.scrollHeight;
  }

  function appendSources(bubble, body, sources) {
    const references = new Map();
    const entries = [];
    for (const source of sources) {
      if (!source || typeof source.session_id !== "string" || !/^[\w-]+$/.test(source.session_id)) continue;
      const citation = Number.isSafeInteger(source.citation) && source.citation > 0 ? source.citation : null;
      const anchored = Number.isSafeInteger(source.start_ms) && source.start_ms >= 0 &&
        !(source.kind === "full" && source.cited === false);
      const href = "/sessions/" + encodeURIComponent(source.session_id) + (anchored ? "#t=" + source.start_ms : "");
      const title = source.title || S.t("chat.recording");
      const metadata = [title, anchored && S.formatTimestamp(source.start_ms), source.speaker].filter(Boolean).join(" · ");
      const item = { source, citation, href, metadata, cited: false };
      entries.push(item);
      // Never guess numbering from array position: access checks can remove entries.
      if (citation) references.set(citation, references.has(citation) ? null : item);
    }

    // Edit only rendered prose, preserving Markdown and literal examples in code.
    const walker = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) {
      const node = walker.currentNode;
      if (node.data.includes("[") && !node.parentElement.closest("code, pre, a")) nodes.push(node);
    }
    for (const node of nodes) {
      let offset = 0;
      const parts = document.createDocumentFragment();
      for (const match of node.data.matchAll(/\[([1-9]\d{0,7})\](?![\](]|\[(?![1-9]\d{0,7}\]))/g)) {
        if (match.index && /[!\\\[]/.test(node.data[match.index - 1])) continue;
        const item = references.get(Number(match[1]));
        if (!item || item.source.cited !== true) continue;
        item.cited = true;
        const label = S.t("chat.sources_open") + " " + match[0] + " · " + item.metadata;
        parts.append(node.data.slice(offset, match.index), S.el("a", {
          class: "chat-citation", href: item.href, text: match[0], title: label, "aria-label": label,
        }));
        offset = match.index + match[0].length;
      }
      if (offset) {
        parts.append(node.data.slice(offset));
        node.replaceWith(parts);
      }
    }

    const cited = entries.filter(item => item.cited);
    const matches = entries.filter(item => !item.cited && item.source.kind === "retrieval");
    const context = entries.filter(item => !item.cited && item.source.kind !== "retrieval");
    function group(key, items, primary) {
      if (!items.length) return;
      const section = S.el("details", { class: "chat-sources" },
        S.el("summary", { text: S.t("chat.sources_" + key) + " (" + items.length + ")" }));
      section.open = primary && items.length <= 3;
      for (const { source, citation, href, metadata } of items) {
        const link = S.el("a", { href, class: "chat-source", title: S.t("chat.sources_open") });
        const heading = S.el("span", { class: "chat-source-heading" });
        if (citation) heading.append(S.el("strong", { text: "[" + citation + "]" }));
        heading.append(metadata);
        link.append(heading);
        const info = [];
        if (source.kind === "retrieval" || source.kind === "full") info.push(S.t("chat.sources_" + source.kind));
        if (source.truncated) info.push(S.t("chat.sources_truncated"));
        if (info.length) link.append(S.el("span", { class: "muted", text: info.join(" · ") }));
        const text = String(source.text || "").replace(/\s+/g, " ").trim();
        if (text) link.append(S.el("q", { text: text.length > 240 ? text.slice(0, 239) + "…" : text }));
        section.append(link);
      }
      bubble.append(section);
    }
    group("cited", cited, true);
    group("matches", matches, !cited.length);
    group("context", context, !cited.length && !matches.length);
  }

  function renderMessage(message) {
    const isUser = message.role === "user";
    const bubble = S.el("div", { class: "chat-bubble " + (isUser ? "user" : "assistant") });

    const body = S.el("div", { class: "chat-bubble-body" });
    if (isUser) {
      body.classList.add("plain");
      body.textContent = message.content || "";
    } else if (message.status === "failed") {
      body.classList.add("plain");
      body.textContent = "⚠️ " + (message.error || "Antwort fehlgeschlagen.");
    } else if (message.status === "streaming") {
      body.classList.add("plain");
      if (message.content) {
        body.textContent = message.content;
        body.append(S.el("span", { class: "chat-cursor", text: "▍" }));
      } else {
        body.append(S.el("span", { class: "chat-typing", text: S.t("chat.thinking") }));
      }
    } else {
      body.append(S.renderMarkdown(message.content || ""));
    }
    bubble.append(body);

    const attachments = message.attachments || [];
    if (attachments.length) {
      const list = S.el("div", { class: "chat-bubble-attachments" });
      attachments.forEach(function (attachment) {
        list.append(renderAttachment(attachment));
      });
      bubble.append(list);
    }
    if (!isUser && Array.isArray(message.sources) && message.sources.length) {
      appendSources(bubble, body, message.sources);
    }
    if (!isUser) {
      const used = renderModelsUsed(message);
      if (used) bubble.append(used);
    }
    return bubble;
  }

  function taskShortLabel(task) {
    const key = "settings.task_models.short_" + task;
    const label = S.t(key);
    return label === key ? task : label;
  }

  // Zeigt immer, welches Modell die Antwort erzeugt hat – bei Spezialaufgaben
  // zusätzlich je Aufgabe (Router, Übersetzen, Protokoll, REG …).
  function renderModelsUsed(message) {
    const used = Array.isArray(message.models_used) ? message.models_used : [];
    const wrap = S.el("span", { class: "chat-models-used" });
    if (used.length) {
      wrap.append(S.el("span", { text: S.t("chat.models_used") + " " }));
      used.forEach(function (item) {
        const chip = S.el("span", { class: "chat-model-chip" });
        chip.append(S.el("strong", { text: taskShortLabel(item.task) }));
        chip.append(document.createTextNode(" " + (item.model || "")));
        wrap.append(chip);
      });
      return wrap;
    }
    if (message.model) {
      wrap.textContent = message.model;
      return wrap;
    }
    return null;
  }

  function renderAttachment(attachment) {
    const url = attachment.url || "#";
    if (attachment.kind === "image") {
      return S.el(
        "a",
        { class: "chat-thumb", href: url, target: "_blank", rel: "noopener" },
        S.el("img", { src: url, alt: attachment.filename || "Bild", loading: "lazy" })
      );
    }
    return S.el("a", { class: "chat-file", href: url, target: "_blank", rel: "noopener", text: "📄 " + (attachment.filename || "Anhang") });
  }

  // --- Modell und Fähigkeiten ----------------------------------------------
  function renderModelSelect() {
    els.model.replaceChildren();
    state.providers.forEach(function (provider) {
      const group = S.el("optgroup", { label: provider.name + (provider.available ? "" : " (offline)") });
      (provider.models || []).forEach(function (model) {
        const capabilities = capabilityText(model.capabilities);
        const suffix = model.installed === false ? " – nicht installiert" : "";
        group.append(
          S.el("option", {
            value: provider.name + "\u0000" + model.id,
            text: model.id + " · " + (model.strength || "?") + capabilities + suffix,
          })
        );
      });
      els.model.append(group);
    });
    syncComposer();
  }

  function capabilityText(capabilities) {
    const keys = Array.isArray(capabilities) ? capabilities : [];
    const labels = keys
      .map(function (key) {
        return state.capabilityLabels[key] || key;
      })
      .filter(function (key) {
        return key !== "Text";
      });
    return labels.length ? " [" + labels.join(", ") + "]" : "";
  }

  function currentModel() {
    const value = els.model.value || "";
    const parts = value.split("\u0000");
    const providerName = parts[0] || "";
    const modelId = parts[1] || "";
    const provider = state.providers.find(function (item) {
      return item.name === providerName;
    });
    const model = provider
      ? (provider.models || []).find(function (item) {
          return item.id === modelId;
        })
      : null;
    return { provider: providerName, model: modelId, info: model || null };
  }

  function onModelChange() {
    const selected = currentModel();
    const info = selected.info;
    const capabilities = info && Array.isArray(info.capabilities) ? info.capabilities : ["text"];
    const labels = capabilities
      .map(function (key) {
        return state.capabilityLabels[key] || key;
      })
      .join(", ");
    els.caps.textContent = info ? S.t("chat.caps") + ": " + labels : "";

    const vision = capabilities.indexOf("vision") !== -1;
    els.attach.disabled = !vision;
    els.attach.title = vision
      ? S.t("chat.image_attach")
      : S.t("chat.no_vision");
    els.file.setAttribute("accept", vision ? "image/*" : "");
    if (!vision) {
      state.pending = [];
      renderPending();
    }
    if (state.current) {
      state.current.provider = selected.provider;
      state.current.model = selected.model;
    }
  }

  // --- Skills ---------------------------------------------------------------
  function renderSkills() {
    els.skills.replaceChildren();
    if (!state.skills.length) {
      els.skills.append(S.el("span", { class: "muted", text: S.t("chat.none") }));
      return;
    }
    state.skills.forEach(function (skill) {
      const checkbox = S.el("input", {
        type: "checkbox",
        value: skill.key,
        title: skill.description || skill.title,
        onChange: toggleSkill,
      });
      checkbox.dataset.key = skill.key;
      const label = S.el("label", { class: "inline-check", title: skill.description || "" }, checkbox, skill.title);
      els.skills.append(label);
    });
    renderSkillChecks();
  }

  function renderSkillChecks() {
    const active = state.current && Array.isArray(state.current.skills) ? state.current.skills : [];
    Array.prototype.forEach.call(els.skills.querySelectorAll("input[type=checkbox]"), function (checkbox) {
      checkbox.checked = active.indexOf(checkbox.dataset.key) !== -1;
    });
  }

  async function toggleSkill() {
    if (!state.current) return;
    const keys = Array.prototype.slice
      .call(els.skills.querySelectorAll("input[type=checkbox]:checked"))
      .map(function (checkbox) {
        return checkbox.dataset.key;
      });
    try {
      const data = await S.jsonPost(
        "/api/chats/" + encodeURIComponent(state.current.id),
        { skills: keys },
        "PATCH"
      );
      state.current = data.chat;
    } catch (error) {
      showError(error);
    }
  }

  // --- Skill-Verwaltung (Modal, aus der Chat-Seitenleiste) ------------------
  async function openSkills() {
    if (!els.skillsModal) return;
    els.skillsModal.classList.remove("hidden");
    resetSkillForm();
    await refreshSkillsAdmin();
    try {
      await loadSkills();
    } catch (error) {
      showError(error);
    }
    renderSkillList();
  }

  function closeSkills() {
    if (els.skillsModal) els.skillsModal.classList.add("hidden");
  }

  async function refreshSkillsAdmin() {
    try {
      const status = await S.api("/api/auth/me");
      state.skillsAdmin = !!(status && (status.multi_user === false
        || (status.user && status.user.role === "admin")));
    } catch (error) {
      state.skillsAdmin = false;
    }
    if (els.skillGlobalWrap) els.skillGlobalWrap.classList.toggle("hidden", !state.skillsAdmin);
  }

  function skillTypeLabel(skill) {
    if (skill.source === "builtin") return S.t("skills.type_builtin");
    return skill.global ? S.t("skills.type_global") : S.t("skills.type_own");
  }

  function renderSkillList() {
    if (!els.skillList) return;
    els.skillList.replaceChildren();
    if (!state.skills.length) {
      els.skillList.append(S.el("p", { class: "muted", text: S.t("skills.none") }));
      return;
    }
    const table = S.el("table");
    table.append(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("skills.name") }),
      S.el("th", { text: S.t("settings.key") }),
      S.el("th", { text: S.t("settings.kind") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    state.skills.forEach(function (skill) {
      const actions = S.el("div", { class: "row" });
      if (skill.editable) {
        actions.append(S.el("button", {
          class: "button ghost", type: "button", text: S.t("common.edit"),
          onClick: function () { startEditSkill(skill); },
        }));
        actions.append(S.el("button", {
          class: "button danger", type: "button", text: S.t("common.delete"),
          onClick: function () { deleteSkill(skill); },
        }));
      }
      body.append(S.el("tr", {},
        S.el("td", {}, S.el("strong", { text: skill.title }), S.el("div", { class: "muted", text: skill.description || "" })),
        S.el("td", {}, S.el("code", { text: skill.key })),
        S.el("td", {}, S.el("span", { class: skill.global ? "badge badge-ok" : "badge", text: skillTypeLabel(skill) })),
        S.el("td", {}, actions)
      ));
    });
    table.append(body);
    els.skillList.append(table);
  }

  function startEditSkill(skill) {
    state.editingSkillKey = skill.key;
    els.skillKey.value = skill.key;
    els.skillKey.disabled = true;
    els.skillTitle.value = skill.title || "";
    els.skillDesc.value = skill.description || "";
    els.skillInstr.value = skill.instruction || "";
    els.skillGlobal.checked = !!skill.global;
    els.skillHint.textContent = S.t("skills.edit_title");
    els.skillCancel.classList.remove("hidden");
    els.skillSubmit.textContent = S.t("settings.update");
    if (els.skillsModal) els.skillsModal.querySelector(".modal-card").scrollTop = 0;
  }

  function resetSkillForm() {
    state.editingSkillKey = "";
    if (els.skillKey) els.skillKey.disabled = false;
    if (els.skillsForm) els.skillsForm.reset();
    if (els.skillHint) els.skillHint.textContent = "";
    if (els.skillCancel) els.skillCancel.classList.add("hidden");
    if (els.skillSubmit) els.skillSubmit.textContent = S.t("skills.submit");
  }

  async function deleteSkill(skill) {
    if (!window.confirm(S.t("skills.confirm_delete").replace("{title}", skill.title))) return;
    try {
      await S.api("/api/chat/skills/" + encodeURIComponent(skill.key), { method: "DELETE" });
      S.toast(S.t("skills.deleted"), "ok");
      await loadSkills();
      if (state.editingSkillKey === skill.key) resetSkillForm();
      renderSkillList();
    } catch (error) {
      showError(error);
    }
  }

  async function submitSkill(event) {
    event.preventDefault();
    const payload = {
      title: els.skillTitle.value.trim(),
      description: els.skillDesc.value.trim(),
      instruction: els.skillInstr.value,
      is_global: !!(els.skillGlobal && els.skillGlobal.checked),
    };
    if (!payload.title || payload.instruction.trim().length < 3) {
      els.skillHint.textContent = S.t("skills.required");
      return;
    }
    try {
      if (state.editingSkillKey) {
        await S.jsonPost(
          "/api/chat/skills/" + encodeURIComponent(state.editingSkillKey),
          payload,
          "PATCH"
        );
        S.toast(S.t("skills.updated"), "ok");
      } else {
        payload.key = els.skillKey.value.trim();
        if (!payload.key) {
          els.skillHint.textContent = S.t("skills.required");
          return;
        }
        await S.jsonPost("/api/chat/skills", payload);
        S.toast(S.t("skills.created"), "ok");
      }
      resetSkillForm();
      await loadSkills();
      renderSkillList();
    } catch (error) {
      els.skillHint.textContent = error.message;
    }
  }

  // --- Anhänge --------------------------------------------------------------
  async function uploadAttachment(file) {
    if (!state.current) return;
    const form = new FormData();
    form.append("file", file, file.name);
    try {
      clearError();
      const data = await S.api(
        "/api/chats/" + encodeURIComponent(state.current.id) + "/attachments",
        { method: "POST", body: form }
      );
      state.pending.push(data.attachment);
      renderPending();
    } catch (error) {
      showError(error);
    }
  }

  function renderPending() {
    els.pending.replaceChildren();
    if (!state.pending.length) {
      els.pending.classList.add("hidden");
      return;
    }
    els.pending.classList.remove("hidden");
    state.pending.forEach(function (attachment, index) {
      const chip = S.el(
        "span",
        { class: "chat-chip" },
        attachment.kind === "image"
          ? S.el("img", { class: "chat-chip-thumb", src: attachment.url, alt: attachment.filename })
          : S.el("span", { text: "📄" }),
        S.el("span", { class: "chat-chip-name", text: attachment.filename }),
        S.el("button", {
          type: "button",
          class: "chat-chip-remove",
          title: "Anhang entfernen",
          text: "×",
          onClick: function () {
            state.pending.splice(index, 1);
            renderPending();
          },
        })
      );
      els.pending.append(chip);
    });
  }

  // --- Senden (optimistisch + Streaming) ------------------------------------
  function scheduleRender() {
    if (state.renderQueued) return;
    state.renderQueued = true;
    requestAnimationFrame(function () {
      state.renderQueued = false;
      renderMessages();
    });
  }

  function csrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)smemo_csrf=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  // Server-Sent-Events eines Requests lesen und ``onEvent`` je Ereignis aufrufen.
  // (S.api parst JSON und ist für SSE nicht geeignet.)
  async function readEventStream(response, onEvent) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const step = await reader.read();
      if (step.done) break;
      buffer += decoder.decode(step.value, { stream: true });
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const chunk = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const line = chunk.split("\n").find(function (item) {
          return item.indexOf("data: ") === 0;
        });
        if (!line) continue;
        try {
          onEvent(JSON.parse(line.slice(6)));
        } catch (error) {
          /* unvollständige/ungültige Zeile ignorieren */
        }
      }
    }
  }

  // POST mit Server-Sent-Events: startet die Antwort und liest den Strom.
  async function streamChat(path, payload, onEvent, signal) {
    const headers = { "Content-Type": "application/json" };
    const token = csrfToken();
    if (token) headers["X-CSRF-Token"] = token;
    const response = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: JSON.stringify(payload),
      signal: signal,
    });
    if (response.status === 401) {
      window.location.href =
        "/login?next=" + encodeURIComponent(window.location.pathname + window.location.search);
      throw new Error("Anmeldung erforderlich");
    }
    if (!response.ok || !response.body) {
      const data = await response.json().catch(function () {
        return {};
      });
      throw new Error((data && data.detail) || "Serverfehler (" + response.status + ").");
    }
    await readEventStream(response, onEvent);
  }

  // GET mit Server-Sent-Events: laufende Antwort erneut verfolgen (nach
  // Seitenwechsel/Neuladen) – der bisherige Text ist bereits geladen.
  async function followChatStream(path, onEvent, signal) {
    const response = await fetch(path, {
      method: "GET",
      credentials: "same-origin",
      headers: { Accept: "text/event-stream" },
      signal: signal,
    });
    if (response.status === 401) {
      window.location.href =
        "/login?next=" + encodeURIComponent(window.location.pathname + window.location.search);
      throw new Error("Anmeldung erforderlich");
    }
    if (!response.ok || !response.body) {
      const data = await response.json().catch(function () {
        return {};
      });
      throw new Error((data && data.detail) || "Serverfehler (" + response.status + ").");
    }
    await readEventStream(response, onEvent);
  }

  function replaceMessage(target, replacement) {
    const index = state.messages.indexOf(target);
    if (index === -1 || !replacement) return;
    state.messages[index] = replacement;
  }

  function streamingMessage() {
    if (!state.messages.length) return null;
    const last = state.messages[state.messages.length - 1];
    return last && last.role === "assistant" && last.status === "streaming" ? last : null;
  }

  function setSending(active) {
    state.busy = active;
    els.send.disabled = active;
    els.send.textContent = active ? "Antwortet …" : S.t("common.send");
  }

  // Bricht einen laufenden POST/GET-Stream ab (z. B. beim Chatwechsel). Der
  // Server arbeitet im Hintergrund weiter – beim Zurückkommen wird nachgeholt.
  function stopStream() {
    if (state.streamAbort) {
      state.streamAbort.abort();
      state.streamAbort = null;
    }
    setSending(false);
  }

  // Kommt man in einen Chat zurück, in dem noch geantwortet wird: „denkt nach …“
  // (bzw. den Teiltext) anzeigen und den Strom wieder verfolgen.
  function resumeStreaming() {
    const message = streamingMessage();
    if (!message) return;
    setSending(true);
    followStream(message);
  }

  // Verbindung unterbrochen, Auftrag läuft weiter: nach kurzer Pause erneut folgen.
  function scheduleRefollow(chatId) {
    setSending(true);
    window.setTimeout(function () {
      if (state.current && state.current.id === chatId) {
        const again = streamingMessage();
        if (again) followStream(again);
      }
    }, 1500);
  }

  async function followStream(message) {
    const chatId = state.current.id;
    const controller = new AbortController();
    state.streamAbort = controller;
    try {
      await followChatStream(
        "/api/chats/" + encodeURIComponent(chatId) + "/messages/stream",
        function (event) {
          if (!state.current || state.current.id !== chatId) return;
          if (event.type === "snapshot") {
            if (event.message) {
              message.content = event.message.content || "";
              message.reasoning = event.message.reasoning || "";
            }
          } else if (event.type === "content") {
            message.content = (message.content || "") + event.delta;
          } else if (event.type === "thinking") {
            message.reasoning = (message.reasoning || "") + event.delta;
          } else if (event.type === "done") {
            if (event.sources && event.message) event.message.sources = event.sources;
            replaceMessage(message, event.message);
            state.current = event.chat || state.current;
          } else if (event.type === "error") {
            message.status = "failed";
            message.error = event.error || "Antwort fehlgeschlagen.";
            if (event.message) replaceMessage(message, event.message);
          }
          scheduleRender();
        },
        controller.signal
      );
    } catch (error) {
      if (!error || error.name !== "AbortError") showError(error);
    } finally {
      const isActive = state.streamAbort === controller;
      if (isActive) state.streamAbort = null;
      if (isActive && state.current && state.current.id === chatId) {
        await refreshChat(chatId);
        if (streamingMessage()) {
          // Verbindung unterbrochen, Auftrag läuft weiter: erneut verfolgen.
          scheduleRefollow(chatId);
        } else {
          setSending(false);
        }
        renderMessages();
        renderChatMeta();
        loadChats();
      }
    }
  }

  // Gespeicherten Stand nachladen (fertige Antwort oder unterbrochene Nachricht).
  async function refreshChat(chatId) {
    try {
      const data = await S.api("/api/chats/" + encodeURIComponent(chatId));
      if (!state.current || state.current.id !== chatId) return;
      state.current = data.chat;
      state.messages = data.messages || [];
    } catch (error) {
      /* Netzfehler: bisherigen Stand behalten */
    }
  }

  async function send() {
    if (!state.current || state.busy) return;
    const content = els.input.value.trim();
    const pending = state.pending.slice();
    if (!content && !pending.length) {
      showError(new Error(S.t("chat.message_required")));
      return;
    }
    const selected = currentModel();
    const chatId = state.current.id;
    clearError();

    // Optimistisch: eigene Nachricht sofort, Antwort als „denkt nach …“.
    const optimistic = {
      id: "pending-user",
      role: "user",
      content: content,
      reasoning: "",
      status: "complete",
      error: "",
      created_at: "",
      attachments: pending.map(function (item) {
        return item;
      }),
    };
    const placeholder = {
      id: "pending-assistant",
      role: "assistant",
      content: "",
      reasoning: "",
      status: "streaming",
      error: "",
      model: selected.model,
      created_at: "",
      attachments: [],
    };
    state.messages.push(optimistic, placeholder);
    state.pending = [];
    els.input.value = "";
    els.input.style.height = "auto";
    renderPending();
    setSending(true);
    renderMessages();

    const controller = new AbortController();
    state.streamAbort = controller;
    try {
      await streamChat(
        "/api/chats/" + encodeURIComponent(chatId) + "/messages/stream",
        {
          content: content,
          provider: selected.provider,
          model: selected.model,
          attachments: pending.map(function (item) {
            return item.id;
          }),
        },
        function (event) {
          if (!state.current || state.current.id !== chatId) return;
          if (event.type === "user") {
            optimistic.id = event.message.id;
            optimistic.attachments = event.message.attachments || [];
          } else if (event.type === "content") {
            placeholder.content += event.delta;
          } else if (event.type === "done") {
            if (event.sources && event.message) event.message.sources = event.sources;
            replaceMessage(placeholder, event.message);
            state.current = event.chat || state.current;
          } else if (event.type === "error") {
            placeholder.status = "failed";
            placeholder.error = event.error || "Antwort fehlgeschlagen.";
            if (event.message) replaceMessage(placeholder, event.message);
          }
          scheduleRender();
        },
        controller.signal
      );
    } catch (error) {
      if (!error || error.name !== "AbortError") {
        placeholder.status = "failed";
        placeholder.error = error.message || String(error);
        showError(error);
      }
    } finally {
      const isActive = state.streamAbort === controller;
      if (isActive) state.streamAbort = null;
      if (isActive && state.current && state.current.id === chatId) {
        if (streamingMessage()) {
          // Verbindung unterbrochen, Auftrag läuft weiter: erneut verfolgen.
          scheduleRefollow(chatId);
        } else {
          setSending(false);
        }
        renderMessages();
        renderChatMeta();
        loadChats();
      }
    }
  }

  // --- Fehler ---------------------------------------------------------------
  function showError(error) {
    els.error.textContent = error && error.message ? error.message : String(error);
    els.error.classList.remove("hidden");
  }

  function clearError() {
    els.error.textContent = "";
    els.error.classList.add("hidden");
  }
})();
