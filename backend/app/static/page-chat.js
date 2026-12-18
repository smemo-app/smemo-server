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
      wrap.append(S.el("span", { class: "tag", style: S.tagStyle(tag.color), text: tag.label }));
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
          title: chat.favorite ? "Favorit entfernen" : "Als Favorit markieren",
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
        S.el("span", { class: "chat-list-preview", text: chat.preview || "Noch keine Nachricht" }),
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
    if (!window.confirm("Diesen Chat mit allen Nachrichten löschen?")) return;
    try {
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
      state.pending = [];
      renderPending();
      const data = await S.api("/api/chats/" + encodeURIComponent(chatId));
      state.current = data.chat;
      state.messages = data.messages || [];
      renderChat();
      renderChatList();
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
      count + (count === 1 ? " Nachricht" : " Nachrichten") + " · verschlüsselt gespeichert";
  }

  // --- Kontext aus Aufnahmen (Plan 03) -------------------------------------
  function renderContext() {
    if (!els.context) return;
    els.context.replaceChildren();
    if (!state.current) return;
    const ids = state.current.context_session_ids || [];
    els.context.append(
      S.el("button", {
        type: "button", class: "button ghost", text: "Kontext wählen",
        onClick: toggleContextPicker,
      })
    );
    if (ids.length) {
      els.context.append(
        S.el("span", { class: "muted", text: ids.length + " Aufnahme(n) als Kontext" })
      );
      els.context.append(
        S.el("button", {
          type: "button", class: "button danger", text: "Kontext löschen",
          onClick: clearContext,
        })
      );
    }
  }

  async function clearContext() {
    if (!state.current) return;
    if (!window.confirm("Kontext dieses Chats entfernen? (Nachrichten bleiben erhalten)")) return;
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
      const current = new Set(state.current.context_session_ids || []);
      els.contextPicker.replaceChildren();
      if (!data.retrieval) {
        els.contextPicker.append(S.el("p", { class: "muted", text: "Volltext-Kontext aktiv (kein Embedding-Modell nötig)." }));
      }
      if (!(data.sources || []).length) {
        els.contextPicker.append(S.el("p", { class: "muted", text: "Keine Aufnahmen verfügbar." }));
      } else {
        data.sources.forEach(function (source) {
          const check = S.el("input", { type: "checkbox", checked: current.has(source.id) ? "checked" : null });
          check.dataset.id = source.id;
          els.contextPicker.append(
            S.el("label", { class: "inline-check" }, check,
              (source.title || source.id) + (source.indexed ? "" : " (nicht indexiert)"))
          );
        });
        els.contextPicker.append(
          S.el("button", { type: "button", class: "button primary", text: "Übernehmen", onClick: applyContext })
        );
      }
      els.contextPicker.classList.remove("hidden");
    } catch (error) { showError(error); }
  }

  async function applyContext() {
    const ids = Array.prototype.slice
      .call(els.contextPicker.querySelectorAll("input[type=checkbox]:checked"))
      .map(function (checkbox) { return checkbox.dataset.id; });
    try {
      const data = await S.jsonPost(
        "/api/chats/" + encodeURIComponent(state.current.id),
        { context_session_ids: ids },
        "PATCH"
      );
      state.current = data.chat;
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
        S.el("p", { class: "muted chat-messages-empty", text: "Noch keine Nachrichten." })
      );
      return;
    }
    state.messages.forEach(function (message) {
      els.messages.append(renderMessage(message));
    });
    els.messages.scrollTop = els.messages.scrollHeight;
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
        body.append(S.el("span", { class: "chat-typing", text: "denkt nach …" }));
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
    if (message.sources && message.sources.length) {
      const list = S.el("div", { class: "chat-bubble-attachments" });
      message.sources.forEach(function (source) {
        list.append(S.el("a", {
          class: "tag",
          style: "background:#2a3140;color:#e6e9ef",
          href: "/sessions/" + source.session_id + "#t=" + (source.start_ms || 0),
          title: source.text || "",
          text: (source.title || "Aufnahme") + " · " + S.formatTimestamp(source.start_ms || 0),
        }));
      });
      bubble.append(list);
    }
    if (message.model && !isUser) {
      bubble.append(S.el("span", { class: "chat-bubble-model muted", text: message.model }));
    }
    return bubble;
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
    els.caps.textContent = info ? "Fähigkeiten: " + labels : "";

    const vision = capabilities.indexOf("vision") !== -1;
    els.attach.disabled = !vision;
    els.attach.title = vision
      ? "Bild als Anhang hinzufügen"
      : "Dieses Modell kann keine Bilder verarbeiten.";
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
      els.skills.append(S.el("span", { class: "muted", text: "keine" }));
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

  // POST mit Server-Sent-Events: liest den Antwortstrom und ruft ``onEvent``
  // für jedes Ereignis auf. (S.api parst JSON und ist für SSE nicht geeignet.)
  async function streamChat(path, payload, onEvent) {
    const headers = { "Content-Type": "application/json" };
    const token = csrfToken();
    if (token) headers["X-CSRF-Token"] = token;
    const response = await fetch(path, {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: JSON.stringify(payload),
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

  function replaceMessage(target, replacement) {
    const index = state.messages.indexOf(target);
    if (index === -1 || !replacement) return;
    state.messages[index] = replacement;
  }

  async function send() {
    if (!state.current || state.busy) return;
    const content = els.input.value.trim();
    const pending = state.pending.slice();
    if (!content && !pending.length) {
      showError(new Error("Bitte eine Nachricht eingeben."));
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
    state.busy = true;
    els.send.disabled = true;
    els.send.textContent = "Antwortet …";
    renderMessages();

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
        }
      );
    } catch (error) {
      placeholder.status = "failed";
      placeholder.error = error.message || String(error);
      showError(error);
    } finally {
      state.busy = false;
      els.send.disabled = false;
      els.send.textContent = "Senden";
      renderMessages();
      renderChatMeta();
      loadChats();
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
