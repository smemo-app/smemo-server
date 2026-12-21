/* Einstellungen: Systemstatus, Stimmprofile, Prompt-Templates. */
(function () {
  "use strict";
  const S = window.Smemo;

  function statusCard(title, name, available, detail) {
    return S.el("div", { class: "status-card" },
      S.el("strong", { text: title }),
      S.el("span", {
        class: available ? "badge badge-ok" : "badge badge-warn",
        text: available ? S.t("settings.available") + ": " + name : S.t("settings.unavailable"),
      }),
      S.el("p", { class: "muted", text: detail || "" })
    );
  }

  async function loadInfo() {
    const container = document.getElementById("engine-list");
    try {
      const info = await S.api("/api/system/info");
      const engines = info.engines || {};
      container.replaceChildren(
        statusCard(S.t("settings.stt"), engines.stt ? engines.stt.name : "-",
          engines.stt && engines.stt.available, engines.stt && engines.stt.detail),
        statusCard(S.t("settings.diarization"), engines.diarization ? engines.diarization.name : "-",
          engines.diarization && engines.diarization.available, engines.diarization && engines.diarization.detail),
        statusCard(S.t("settings.embeddings"), engines.embedding ? engines.embedding.name : "-",
          engines.embedding && engines.embedding.available, engines.embedding && engines.embedding.detail),
        statusCard("LLM (" + (info.llm.provider_type || "ollama") + ")", info.llm.active_model,
          info.llm.available, info.llm.detail)
      );
      document.getElementById("config-dump").textContent = JSON.stringify({
        config: info.config,
        llm_models: info.llm.models,
        llm_url_allowed: info.llm_url_allowed,
        llm_url_reason: info.llm_url_reason,
        ffmpeg_available: info.ffmpeg_available,
        version: info.version,
      }, null, 2);
      const timeoutHint = document.getElementById("llm-timeout-hint");
      if (timeoutHint) {
        const seconds = info.config && info.config.ollama_timeout_seconds;
        timeoutHint.textContent =
          S.t("settings.timeout_hint") + " " +
          (seconds ? Math.round(seconds) + " s" : S.t("settings.unknown")) +
          S.t("settings.ollama_timeout_hint");
      }
      const hardwareHint = document.getElementById("hardware-hint");
      if (hardwareHint) {
        const cfg = info.config || {};
        const wanted = cfg.whisper_device === "cuda" ? S.t("settings.gpu_cuda") : S.t("settings.cpu");
        const running =
          cfg.whisper_effective_device === "cuda" ? S.t("settings.gpu_cuda") : S.t("settings.cpu");
        const compute = cfg.whisper_effective_compute_type || "";
        const cuda = cfg.cuda_available ? S.t("settings.yes") : S.t("settings.no");
        let text =
          S.t("settings.transcribe_on") + " " + running +
          (compute ? " (" + compute + ")" : "") +
          " · " + S.t("settings.wanted") + " " + wanted +
          " · " + S.t("settings.cuda") + " " + cuda;
        if (cfg.whisper_device === "cuda" && running !== S.t("settings.gpu_cuda")) {
          text += S.t("settings.fallback_cpu");
        }
        if (cfg.cuda_available && !cfg.cuda_usable) {
          text += S.t("settings.cuda_missing_libs");
        }
        if (cfg.whisper_fallback_reason) {
          text += S.t("settings.fallback_reason") + cfg.whisper_fallback_reason;
        }
        hardwareHint.textContent = text;
      }
      const badge = document.getElementById("status-badge");
      if (badge) {
        badge.textContent = info.llm.available ? S.t("settings.llm_ready") : S.t("settings.llm_offline");
        badge.className = info.llm.available ? "badge badge-ok" : "badge badge-warn";
      }
    } catch (error) {
      container.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  // STT-Katalog (Hardware, installierte Modelle, wirksame Vorgabe).
  async function loadStt() {
    const container = document.getElementById("stt-status");
    if (!container) return;
    try {
      const data = await S.api("/api/stt/options");
      const defaultInfo = data.default || {};
      const items = [];
      items.push(S.el("p", { class: "muted", text: data.cuda_available ? S.t("stt.cuda_yes") : S.t("stt.cuda_no") }));
      if (defaultInfo.model) {
        items.push(S.el("p", {
          class: "muted",
          text: S.t("stt.effective") + ": " + defaultInfo.model + " · " + defaultInfo.device + "/" + defaultInfo.compute_type
            + (data.default_label ? " (" + data.default_label + ")" : ""),
        }));
      }
      items.push(S.el("p", {
        class: "muted",
        text: S.t("stt.installed") + ": " + ((data.installed_models || []).join(", ") || "–"),
      }));
      container.replaceChildren.apply(container, items);
      // Hardware-Empfehlung anzeigen (nur Hinweis – die Wahl trifft der Admin).
      const rec = document.getElementById("stt-recommendation");
      if (rec) {
        rec.textContent = data.recommended_model
          ? S.t("stt.recommended") + ": " + data.recommended_model
          : "";
      }
      await renderSttModelSelect(data);
    } catch (error) {
      container.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  // Globales Whisper-Modell (STT) + Live-Vorschau-Modell auswählen.
  async function renderSttModelSelect(catalog) {
    const select = document.getElementById("stt-model");
    if (!select) return;
    let config = {};
    try {
      const info = await S.api("/api/system/info");
      config = (info && info.config) || {};
    } catch (error) {
      /* Abschnitt ist optional (z. B. ohne Adminrechte im Token-Betrieb). */
    }
    const models = catalog.models || [];
    const installed = new Set(catalog.installed_models || []);
    const known = installed.size > 0;

    // Globales Modell (gilt für alle Nutzer).
    select.replaceChildren();
    models.forEach(function (name) {
      const missing = known && !installed.has(name);
      select.appendChild(S.el("option", {
        value: name,
        text: name + (missing ? S.t("settings.stt_model.not_installed") : ""),
      }));
    });
    const current = config.whisper_model || catalog.configured_model || "";
    if (current && models.indexOf(current) === -1) {
      select.appendChild(S.el("option", { value: current, text: current }));
    }
    select.value = current || models[0] || "";

    // Live-Vorschau-Modell (leer = Hauptmodell).
    const liveSelect = document.getElementById("stt-live-model");
    if (liveSelect) {
      liveSelect.replaceChildren(S.el("option", {
        value: "", text: S.t("stt.live_model_default"),
      }));
      models.forEach(function (name) {
        liveSelect.appendChild(S.el("option", { value: name, text: name }));
      });
      const live = config.whisper_live_model || "";
      if (live && models.indexOf(live) === -1) {
        liveSelect.appendChild(S.el("option", { value: live, text: live }));
      }
      liveSelect.value = live;
    }
  }

  const sttModelForm = document.getElementById("stt-model-form");
  if (sttModelForm) {
    sttModelForm.addEventListener("submit", async function (event) {
      event.preventDefault();
      const select = document.getElementById("stt-model");
      const model = select ? select.value.trim() : "";
      if (!model) return;
      const payload = { whisper_model: model };
      const liveSelect = document.getElementById("stt-live-model");
      if (liveSelect) payload.whisper_live_model = liveSelect.value.trim();
      try {
        await S.jsonPost("/api/settings", payload, "PATCH");
        S.toast(S.t("settings.stt_model.saved"), "ok");
        loadStt();
      } catch (error) {
        S.toast(error.message, "error");
      }
    });
  }

  async function loadProfiles() {
    const container = document.getElementById("profile-list");
    try {
      const data = await S.api("/api/profiles");
      container.replaceChildren();
      const profiles = data.profiles || [];
      if (!profiles.length) {
        container.appendChild(S.el("p", { class: "muted", text: S.t("settings.no_profiles") }));
        return;
      }
      const table = S.el("table");
      table.appendChild(S.el("thead", {}, S.el("tr", {},
        S.el("th", { text: S.t("people.name") }),
        S.el("th", { text: S.t("settings.material") }),
        S.el("th", { text: S.t("settings.created") }),
        S.el("th", { text: "" })
      )));
      const body = S.el("tbody");
      profiles.forEach(function (profile) {
        body.appendChild(S.el("tr", {},
          S.el("td", { text: profile.name }),
          S.el("td", { text: Math.round(profile.sample_seconds || 0) + " s" }),
          S.el("td", { text: (profile.created_at || "").replace("T", " ").slice(0, 16) }),
          S.el("td", {}, S.el("button", {
            class: "button danger", type: "button", text: S.t("common.delete"),
            onclick: async function () {
              if (!window.confirm(S.t("settings.delete_profile"))) return;
              try {
                await S.api("/api/profiles/" + profile.id, { method: "DELETE" });
                S.toast(S.t("settings.profile_deleted"), "ok");
                loadProfiles();
              } catch (error) { S.toast(error.message, "error"); }
            },
          }))
        ));
      });
      table.appendChild(body);
      container.appendChild(table);
    } catch (error) {
      container.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }


  let providerData = [];
  let defaultProvider = "";

  // Aufgaben, die einem Modell zugewiesen werden können (Reihenfolge = Anzeige).
  const TASK_KEYS = ["router_eval", "tagging", "translate", "protocol", "reg", "chat"];
  // Aktuelle Zuordnung: Aufgabe -> {provider, model} (explizit gesetzt).
  let taskMap = {};
  // Effektive Zuordnung inkl. Fallback: Aufgabe -> {provider, model}.
  let effectiveTasks = {};
  // Modelle, die im Chat auswählbar sind.
  let chatModels = [];

  async function loadTaskConfig() {
    try {
      const data = await S.api("/api/llm/tasks");
      taskMap = data.task_model_map || {};
      effectiveTasks = data.effective_for_location || {};
      chatModels = data.chat_models || [];
    } catch (error) {
      // Nur Admins dürfen das; ohne Rechte bleiben die Zuordnungen leer.
      taskMap = {};
      effectiveTasks = {};
      chatModels = [];
    }
  }

  async function loadProviders() {
    const select = document.getElementById("prompt-provider");
    const list = document.getElementById("prompt-model-list");
    try {
      const data = await S.api("/api/llm/providers");
      providerData = data.providers || [];
      defaultProvider = data.default_provider || "";
      select.replaceChildren(S.el("option", { value: "", text: S.t("settings.default_provider") }));
      list.replaceChildren();
      providerData.forEach(function (provider) {
        select.appendChild(S.el("option", {
          value: provider.name,
          text: provider.name + " (" + provider.type + ")"
            + (provider.available ? "" : " – offline"),
        }));
        (provider.models || []).forEach(function (model) {
          list.appendChild(S.el("option", {
            value: model.id,
            label: model.id + (model.strength ? " · " + model.strength : "")
              + (model.installed === false ? S.t("settings.proposal_not_installed") : ""),
          }));
        });
      });
      renderProviderStatus();
      renderSuggestions();
      await loadTaskConfig();
      renderModelList();
      await loadDefaultModel();
      renderTaskAssign();
      await loadRagEmbedding();
      await loadHardwareRec();
    } catch (error) {
      document.getElementById("engine-list").appendChild(
        S.el("p", { class: "error-line", text: S.t("settings.llm_provider_error") + ": " + error.message })
      );
    }
  }

  function renderProviderStatus() {
    const container = document.getElementById("llm-provider-list");
    if (!container) return;
    container.replaceChildren();
    if (!providerData.length) {
      container.appendChild(S.el("p", { class: "muted", text: S.t("settings.no_providers") }));
      return;
    }
    providerData.forEach(function (provider) {
      const details = S.el("details", { class: "details" });
      details.appendChild(S.el("summary", {}, 
        S.el("strong", { text: provider.name + " · " + provider.type }),
        S.el("span", {
          class: provider.available ? "badge badge-ok" : "badge badge-warn",
          text: provider.available ? S.t("settings.available") : S.t("settings.offline"),
        }),
        S.el("span", { class: "muted", text: "  " + (provider.url || "") })
      ));
      if (provider.detail) {
        details.appendChild(S.el("p", { class: "muted", text: provider.detail }));
      }
      if ((provider.models || []).length) {
        const table = S.el("table");
        table.appendChild(S.el("thead", {}, S.el("tr", {},
          S.el("th", { text: S.t("settings.model") }),
          S.el("th", { text: S.t("settings.strength") }),
          S.el("th", { text: S.t("dashboard.note") })
        )));
        const body = S.el("tbody");
        provider.models.forEach(function (model) {
          const note = (model.note || "")
            + (model.installed === false ? S.t("settings.suggestion_not_installed") : "");
          body.appendChild(S.el("tr", {},
            S.el("td", {}, S.el("code", { text: model.id })),
            S.el("td", { text: model.strength || S.t("settings.unknown") }),
            S.el("td", { class: "muted", text: note })
          ));
        });
        table.appendChild(body);
        details.appendChild(table);
      }
      container.appendChild(details);
    });
  }

  async function loadPrompts() {
    const container = document.getElementById("prompt-list");
    try {
      const data = await S.api("/api/prompts");
      container.replaceChildren();
      const table = S.el("table");
      table.appendChild(S.el("thead", {}, S.el("tr", {},
        S.el("th", { text: S.t("settings.key") }),
        S.el("th", { text: S.t("settings.title_label") }),
        S.el("th", { text: S.t("settings.provider") }),
        S.el("th", { text: S.t("settings.model") }),
        S.el("th", { text: S.t("settings.categories") }),
        S.el("th", { text: S.t("settings.kind") }),
        S.el("th", { text: "" })
      )));
      const body = S.el("tbody");
      (data.prompts || []).forEach(function (prompt) {
        const actions = prompt.source === "custom"
          ? S.el("button", {
              class: "button danger", type: "button", text: S.t("common.delete"),
              onclick: async function () {
                if (!window.confirm(S.t("settings.delete_template"))) return;
                try {
                  await S.api("/api/prompts/" + prompt.key, { method: "DELETE" });
                  S.toast(S.t("settings.template_deleted"), "ok");
                  loadPrompts();
                } catch (error) { S.toast(error.message, "error"); }
              },
            })
          : S.el("span", { class: "muted", text: "–" });
        const categories = (prompt.categories || []).join(", ");
        body.appendChild(S.el("tr", {},
          S.el("td", {}, S.el("code", { text: prompt.key })),
          S.el("td", { text: prompt.title }),
          S.el("td", { class: "muted", text: prompt.provider || S.t("settings.standard") }),
          S.el("td", { class: "muted", text: prompt.model || S.t("settings.standard") }),
          S.el("td", { class: "muted", text: categories || "–" }),
          S.el("td", { text: prompt.source === "custom" ? S.t("settings.custom") : S.t("settings.builtin") }),
          S.el("td", {}, actions)
        ));
      });
      table.appendChild(body);
      container.appendChild(table);
    } catch (error) {
      container.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  // -- Ollama-Modell herunterladen (nur Admins) -----------------------------
  const modelPullForm = document.getElementById("model-pull-form");
  const modelInput = document.getElementById("model-name");
  const modelButton = document.getElementById("model-pull-button");
  const modelStatus = document.getElementById("model-pull-status");
  const modelProgress = document.getElementById("model-pull-progress");
  const modelList = document.getElementById("model-list");
  const suggestionList = document.getElementById("model-suggestions");
  let pullTimer = null;
  let lastPullStatus = "";
  let pullPolled = false;

  function currentProvider() {
    return (
      providerData.find(function (item) { return item.name === defaultProvider; }) ||
      providerData[0] ||
      null
    );
  }

  function renderSuggestions() {
    suggestionList.replaceChildren();
    const seen = new Set();
    providerData.forEach(function (provider) {
      (provider.models || []).forEach(function (model) {
        if (!model || !model.id || seen.has(model.id)) return;
        seen.add(model.id);
        suggestionList.appendChild(S.el("option", { value: model.id }));
      });
    });
  }

  function renderModelList() {
    modelList.replaceChildren();
    const provider = currentProvider();
    if (!provider) {
      modelList.appendChild(
        S.el("p", { class: "muted", text: S.t("settings.no_provider") })
      );
      return;
    }
    if (provider.type !== "ollama") {
      modelList.appendChild(S.el("p", {
        class: "muted",
        text:
          S.t("settings.ollama_local_only") + " " +
          "(aktueller Typ: " + provider.type + ").",
      }));
      return;
    }
    const models = provider.models || [];
    if (!models.length) {
      modelList.appendChild(
        S.el("p", { class: "muted", text: S.t("settings.no_models") })
      );
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("settings.model") }),
      S.el("th", { text: S.t("settings.strength") }),
      S.el("th", { text: S.t("dashboard.status") }),
      S.el("th", { text: S.t("settings.chat_models.col") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    models.forEach(function (model) {
      const installed = model.installed !== false;
      const action = installed
        ? S.el("span", { class: "row", style: "gap:6px" },
            S.el("button", {
              class: "button ghost", type: "button", text: S.t("settings.update"),
              title: S.t("settings.update_title"),
              onclick: function () { pullModel(model.id); },
            }),
            S.el("button", {
              class: "button danger", type: "button", text: S.t("settings.remove"),
              onclick: function () { deleteModel(model.id); },
            })
          )
        : S.el("button", {
            class: "button ghost",
            type: "button",
            text: S.t("settings.load"),
            onclick: function () {
              modelInput.value = model.id;
              modelInput.focus();
            },
          });
      const chatCell = installed
        ? S.el("td", {}, chatCheckbox(model))
        : S.el("td", { class: "muted", text: "–" });
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("code", { text: model.id })),
        S.el("td", { class: "muted", text: model.strength || S.t("settings.unknown") }),
        S.el("td", {}, S.el("span", {
          class: installed ? "badge badge-ok" : "badge",
          text: installed ? S.t("settings.installed") : S.t("settings.suggestion"),
        })),
        chatCell,
        S.el("td", {}, action)
      ));
    });
    table.appendChild(body);
    modelList.appendChild(table);
  }

  // Checkbox „Im Chat": aktiviert ein Modell für die Chat-Auswahl (mehrere möglich).
  function chatCheckbox(model) {
    const box = S.el("input", { type: "checkbox" });
    box.checked = chatModels.indexOf(model.id) !== -1;
    box.addEventListener("change", function () {
      const next = chatModels.slice();
      const index = next.indexOf(model.id);
      if (box.checked && index === -1) next.push(model.id);
      if (!box.checked && index !== -1) next.splice(index, 1);
      saveChatModels(next);
    });
    return S.el("label", { class: "inline-check", title: S.t("settings.chat_models.hint") }, box);
  }

  async function saveChatModels(models) {
    try {
      const data = await S.jsonPost(
        "/api/llm/tasks/chat-models",
        { models: models },
        "PATCH"
      );
      chatModels = data.chat_models || models;
      S.toast(S.t("settings.chat_models.saved"), "ok");
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  // -- Standard-Modell (Fallback) und effektive Zuordnung -------------------
  function installedModelIds() {
    const seen = [];
    providerData.forEach(function (provider) {
      (provider.models || []).forEach(function (model) {
        if (model && model.id && model.installed !== false && seen.indexOf(model.id) === -1) {
          seen.push(model.id);
        }
      });
    });
    return seen;
  }

  async function loadDefaultModel() {
    const select = document.getElementById("default-model");
    if (!select) return;
    let current = "";
    try {
      const info = await S.api("/api/system/info");
      current = (info.config && info.config.ollama_model) || "";
    } catch (error) {
      /* optional */
    }
    select.replaceChildren();
    const ids = installedModelIds();
    if (current && ids.indexOf(current) === -1) ids.unshift(current);
    if (!ids.length) {
      select.appendChild(S.el("option", { value: "", text: S.t("settings.no_models") }));
      return;
    }
    ids.forEach(function (id) {
      select.appendChild(S.el("option", { value: id, text: id }));
    });
    select.value = current || ids[0];
  }

  const defaultModelSave = document.getElementById("default-model-save");
  if (defaultModelSave) {
    defaultModelSave.addEventListener("click", async function () {
      const select = document.getElementById("default-model");
      const model = select ? select.value.trim() : "";
      if (!model) return;
      try {
        await S.jsonPost("/api/settings", { ollama_model: model }, "PATCH");
        S.toast(S.t("settings.default_model_saved"), "ok");
        await loadTaskConfig();
        renderTaskAssign();
      } catch (error) {
        S.toast(error.message, "error");
      }
    });
  }

  // Aufgaben-Zuordnung: pro Aufgabe ein Dropdown (genau ein Modell).
  function renderTaskAssign() {
    const container = document.getElementById("task-assign");
    if (!container) return;
    const ids = installedModelIds();
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("settings.task_models.task") }),
      S.el("th", { text: S.t("settings.task_models.model") })
    )));
    const body = S.el("tbody");
    TASK_KEYS.forEach(function (task) {
      const current = taskMap[task] || null;
      const effective = (effectiveTasks[task] || {}).model || "";
      const select = S.el("select", { class: "task-model-select" });
      select.appendChild(S.el("option", {
        value: "",
        text: S.t("settings.task_assign.standard") + (effective ? " (" + effective + ")" : ""),
      }));
      const seen = new Set();
      ids.forEach(function (id) {
        if (seen.has(id)) return;
        seen.add(id);
        select.appendChild(S.el("option", { value: id, text: id }));
      });
      // Aktuell gesetztes Modell ergänzen, falls (noch) nicht installiert.
      if (current && current.model && !seen.has(current.model)) {
        select.appendChild(S.el("option", { value: current.model, text: current.model }));
      }
      select.value = current && current.model ? current.model : "";
      select.addEventListener("change", function () {
        saveTaskModel(task, select.value);
      });
      body.appendChild(S.el("tr", {},
        S.el("td", { text: S.t("settings.task_models.full_" + task) }),
        S.el("td", {}, select)
      ));
    });
    table.appendChild(body);
    container.replaceChildren(table);
  }

  async function saveTaskModel(task, model) {
    const provider = (currentProvider() && currentProvider().name) || "local";
    try {
      await S.jsonPost(
        "/api/llm/tasks",
        { task: task, provider: provider, model: model },
        "PATCH"
      );
      S.toast(S.t("settings.task_assign.saved"), "ok");
      await loadTaskConfig();
      renderTaskAssign();
    } catch (error) {
      S.toast(error.message, "error");
      renderTaskAssign();
    }
  }

  // -- RAG-Embedding-Modell (Ollama) ----------------------------------------
  // Aktuell konfiguriertes Embedding-Modell für das Retrieval im Chat.
  let ragEmbeddingModel = "";

  async function loadRagEmbedding() {
    const select = document.getElementById("rag-embedding-model");
    if (!select) return;
    try {
      const info = await S.api("/api/system/info");
      ragEmbeddingModel = (info.config && info.config.rag_embedding_model) || "";
    } catch (error) {
      ragEmbeddingModel = "";
    }
    renderRagEmbedding();
  }

  function renderRagEmbedding() {
    const select = document.getElementById("rag-embedding-model");
    if (!select) return;
    const ids = installedModelIds();
    if (ragEmbeddingModel && ids.indexOf(ragEmbeddingModel) === -1) {
      ids.unshift(ragEmbeddingModel);
    }
    select.replaceChildren();
    if (!ids.length) {
      select.appendChild(S.el("option", { value: "", text: S.t("settings.no_models") }));
      return;
    }
    ids.forEach(function (id) {
      select.appendChild(S.el("option", { value: id, text: id }));
    });
    select.value = ragEmbeddingModel || ids[0];
  }

  const ragEmbeddingSave = document.getElementById("rag-embedding-save");
  if (ragEmbeddingSave) {
    ragEmbeddingSave.addEventListener("click", async function () {
      const select = document.getElementById("rag-embedding-model");
      const model = select ? select.value.trim() : "";
      if (!model) return;
      try {
        await S.jsonPost("/api/settings", { rag_embedding_model: model }, "PATCH");
        ragEmbeddingModel = model;
        S.toast(S.t("settings.rag.saved"), "ok");
      } catch (error) {
        S.toast(error.message, "error");
      }
    });
  }

  // -- Hardware + Modell-Empfehlungen (low/medium/high) ---------------------
  let hardwareReport = null;
  let hwStatus = null;

  function taskLabel(task) {
    const key = "settings.task_models.short_" + task;
    const label = S.t(key);
    return label === key ? task : label;
  }

  function installedSet() {
    return new Set(installedModelIds());
  }

  // Alle Modelle einer Stufe (Aufgaben + Embedding), ohne Duplikate.
  function tierModels(rec) {
    const models = [];
    Object.keys((rec && rec.tasks) || {}).forEach(function (task) {
      const model = rec.tasks[task];
      if (model && models.indexOf(model) === -1) models.push(model);
    });
    if (rec && rec.embedding && models.indexOf(rec.embedding) === -1) {
      models.push(rec.embedding);
    }
    return models;
  }

  // Empfohlene Modelle einer Stufe, die noch nicht installiert sind.
  function missingModelsForTier(tier) {
    const rec = hardwareReport && hardwareReport.tiers && hardwareReport.tiers[tier];
    if (!rec) return [];
    const installed = installedSet();
    // Ohne bekannte Modellliste (z. B. Provider offline) keine Aussage möglich.
    if (!installed.size) return [];
    return tierModels(rec).filter(function (model) { return !installed.has(model); });
  }

  // Modellname; nicht installierte Modelle werden rot markiert.
  function modelCode(model, installed) {
    if (!model || model === "–") return S.el("code", { text: model || "–" });
    const missing = installed.size > 0 && !installed.has(model);
    return S.el("code", {
      class: missing ? "hw-missing" : "",
      title: missing ? S.t("settings.hardware_rec.not_installed") : "",
      text: model,
    });
  }

  async function loadHardwareRec() {
    const container = document.getElementById("hw-rec");
    if (!container) return;
    let report;
    try {
      report = await S.api("/api/system/hardware");
    } catch (error) {
      container.replaceChildren(S.el("p", { class: "muted", text: "–" }));
      return;
    }
    // STT-Katalog separat: liefert die installierten Whisper-Modelle für die
    // Rot-Markierung des empfohlenen Transkriptions-Modells. Optional.
    let sttCatalog = {};
    try { sttCatalog = await S.api("/api/stt/options"); } catch (error) { /* optional */ }
    renderHardwareRec(report, sttCatalog);
  }

  function renderHardwareRec(report, sttCatalog) {
    const container = document.getElementById("hw-rec");
    if (!container) return;
    hardwareReport = report || {};
    sttCatalog = sttCatalog || {};
    const hw = hardwareReport.hardware || {};
    const tiers = hardwareReport.tiers || {};
    const current = (hardwareReport.recommended && hardwareReport.recommended.tier) || hw.tier || "";
    const installed = installedSet();
    const whisperInstalled = new Set(sttCatalog.installed_models || []);
    const whisperKnown = whisperInstalled.size > 0;
    container.replaceChildren();

    const gpuText = hw.gpu_name
      ? hw.gpu_name + (hw.vram_gb ? " (" + hw.vram_gb + " GB " + S.t("dashboard.hardware_rec.vram") + ")" : "")
      : S.t("dashboard.hardware_rec.none");
    container.appendChild(S.el("p", { class: "muted",
      text: S.t("dashboard.hardware_rec.detected") + ": "
        + (hw.cpu_cores || "?") + " " + S.t("dashboard.hardware_rec.cpu")
        + " · " + (hw.ram_gb || "?") + " GB " + S.t("dashboard.hardware_rec.ram")
        + " · " + S.t("dashboard.hardware_rec.gpu") + ": " + gpuText
    }));
    container.appendChild(S.el("p", { class: "muted hw-legend",
      text: S.t("settings.hardware_rec.legend") }));

    // Empfohlenes Transkriptions-(STT-)Modell für die erkannte Hardware.
    const sttRec = hardwareReport.stt || {};
    if (sttRec.model) {
      const sttMissing = whisperKnown && !whisperInstalled.has(sttRec.model);
      const sttLine = S.el("div", { class: "muted hw-stt" },
        S.t("dashboard.hardware_rec.stt") + ": ");
      sttLine.appendChild(S.el("code", {
        class: sttMissing ? "hw-missing" : "",
        title: sttMissing ? S.t("settings.hardware_rec.not_installed") : "",
        text: sttRec.model,
      }));
      sttLine.appendChild(S.el("span", {
        text: " · " + (sttRec.device === "cuda" ? S.t("settings.gpu_cuda") : S.t("settings.cpu")),
      }));
      // Empfehlung direkt als globales Modell übernehmen (wie bei den Aufgaben).
      sttLine.appendChild(S.el("button", {
        class: "button ghost hw-apply", type: "button",
        text: S.t("dashboard.hardware_rec.apply"),
        onclick: function () { applySttRecommendation(sttRec.model); },
      }));
      container.appendChild(sttLine);
    }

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
          S.el("td", {}, modelCode(rec.tasks[task], installed))
        ));
      });
      if (rec.stt_model) {
        tbody.appendChild(S.el("tr", {},
          S.el("td", { text: S.t("dashboard.hardware_rec.stt") }),
          S.el("td", {}, modelCode(rec.stt_model, whisperInstalled))
        ));
      }
      table.appendChild(tbody);
      card.appendChild(table);
      const embedLine = S.el("div", { class: "hw-line" },
        S.t("dashboard.hardware_rec.embedding") + ": ");
      embedLine.appendChild(modelCode(rec.embedding || "–", installed));
      card.appendChild(embedLine);
      card.appendChild(S.el("button", {
        class: "button ghost hw-apply", type: "button",
        text: S.t("dashboard.hardware_rec.apply"),
        onclick: function () { applyRecommendation(tier); },
      }));
      grid.appendChild(card);
    });
    container.appendChild(grid);

    if (hwStatus) {
      container.appendChild(S.el("p", { class: "hw-status " + hwStatus.kind, text: hwStatus.text }));
    }
  }

  async function applyRecommendation(tier) {
    try {
      await S.jsonPost("/api/llm/tasks/apply-recommendation", { tier: tier });
      const missing = missingModelsForTier(tier);
      if (missing.length) {
        hwStatus = {
          kind: "warn",
          text: S.t("settings.hardware_rec.missing") + " " + missing.join(", "),
        };
        S.toast(S.t("settings.hardware_rec.missing_short"), "error");
      } else {
        hwStatus = { kind: "ok", text: S.t("dashboard.hardware_rec.applied") };
        S.toast(S.t("dashboard.hardware_rec.applied"), "ok");
      }
      loadProviders();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  // Empfohlenes Transkriptions-Modell als globale Vorgabe übernehmen.
  async function applySttRecommendation(model) {
    if (!model) return;
    try {
      await S.jsonPost("/api/settings", { whisper_model: model }, "PATCH");
      S.toast(S.t("settings.hardware_rec.stt_applied") + " " + model, "ok");
      // STT-Sektion (Auswahl + wirksames Modell) und Empfehlung neu laden.
      loadStt();
      loadHardwareRec();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  function renderPull(job) {
    const status = (job && job.status) || "idle";
    if (status === "running") {
      const percent = job.total > 0 ? Math.round((job.completed / job.total) * 100) : 0;
      modelProgress.classList.remove("hidden");
      modelProgress.value = percent;
      modelStatus.textContent =
        (job.model || "") + " · " + (job.step || S.t("settings.running")) +
        (job.total > 0 ? " · " + percent + " %" : " …");
      return;
    }
    modelProgress.classList.add("hidden");
    if (status === "done") {
      modelStatus.textContent = job.detail || S.t("settings.download_done");
    } else if (status === "error") {
      modelStatus.textContent = S.t("common.error") + ": " + (job.detail || S.t("settings.unknown"));
    } else {
      modelStatus.textContent = "";
    }
  }

  async function pollPull() {
    try {
      const data = await S.api("/api/llm/models/pull");
      const job = data.job || {};
      const previous = lastPullStatus;
      renderPull(job);
      lastPullStatus = job.status || "idle";
      if (pullPolled && job.status === "done" && previous !== "done") {
        S.toast(S.t("settings.model_downloaded") + ": " + job.model, "ok");
        loadProviders();
      }
      if (job.status === "running") {
        if (!pullTimer) pullTimer = window.setInterval(pollPull, 1500);
      } else if (pullTimer) {
        window.clearInterval(pullTimer);
        pullTimer = null;
      }
      pullPolled = true;
    } catch (error) {
      // Status ist optional (z. B. ohne Adminrechte im Token-Betrieb).
    }
  }

  modelPullForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    const model = modelInput.value.trim();
    if (!model) {
      S.toast(S.t("settings.model_name_required"), "error");
      return;
    }
    modelButton.disabled = true;
    try {
      await S.jsonPost("/api/llm/models/pull", { model: model });
      S.toast(S.t("settings.download_started") + " " + model, "ok");
      modelProgress.classList.remove("hidden");
      modelProgress.value = 0;
      lastPullStatus = "running";
      if (!pullTimer) pullTimer = window.setInterval(pollPull, 1500);
    } catch (error) {
      S.toast(error.message, "error");
      if (error.message.indexOf(S.t("settings.already_running")) !== -1) {
        pollPull();
      }
    } finally {
      modelButton.disabled = false;
    }
  });

  document.getElementById("info-refresh").addEventListener("click", loadInfo);

  async function pullModel(name) {
    try {
      await S.jsonPost("/api/llm/models/pull", { model: name });
      S.toast(S.t("settings.download_update_started") + " " + name, "ok");
      modelProgress.classList.remove("hidden");
      modelProgress.value = 0;
      lastPullStatus = "running";
      if (!pullTimer) pullTimer = window.setInterval(pollPull, 1500);
    } catch (error) { S.toast(error.message, "error"); }
  }

  async function deleteModel(name) {
    if (!window.confirm(S.t("settings.confirm_remove_model").replace("{name}", name))) return;
    try {
      await S.jsonPost("/api/llm/models/delete", { model: name });
      S.toast(S.t("settings.model_removed") + " " + name, "ok");
      loadProviders();
    } catch (error) { S.toast(error.message, "error"); }
  }

  document.getElementById("profile-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const name = document.getElementById("profile-name").value.trim();
    const file = document.getElementById("profile-file").files[0];
    if (!name || !file) { S.toast(S.t("settings.name_sample_required"), "error"); return; }
    const data = new FormData();
    data.append("name", name);
    data.append("file", file);
    try {
      await S.api("/api/profiles", { method: "POST", body: data });
      S.toast(S.t("settings.profile_created"), "ok");
      document.getElementById("profile-form").reset();
      loadProfiles();
    } catch (error) { S.toast(error.message, "error"); }
  });

  // Key aus Titel ableiten: nur a–z, 0–9, _ und - sind erlaubt.
  function slugify(value) {
    return (value || "")
      .toLowerCase()
      .replace(/[äàâ]/g, "a").replace(/[öòô]/g, "o").replace(/[üùû]/g, "u").replace(/ß/g, "ss")
      .replace(/[^a-z0-9_-]+/g, "_")
      .replace(/^[^a-z0-9]+/, "")
      .replace(/_+$/g, "")
      .slice(0, 40);
  }

  const promptKeyInput = document.getElementById("prompt-key");
  const promptTitleInput = document.getElementById("prompt-title");
  let promptKeyTouched = false;
  if (promptKeyInput) {
    promptKeyInput.addEventListener("input", function () { promptKeyTouched = true; });
  }
  if (promptTitleInput && promptKeyInput) {
    promptTitleInput.addEventListener("input", function () {
      if (!promptKeyTouched) promptKeyInput.value = slugify(promptTitleInput.value);
    });
  }

  document.getElementById("prompt-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const title = document.getElementById("prompt-title").value.trim();
    const key = slugify(document.getElementById("prompt-key").value) || slugify(title);
    if (key.length < 2) {
      S.toast(S.t("settings.key_invalid"), "error");
      if (promptKeyInput) promptKeyInput.focus();
      return;
    }
    const payload = {
      key: key,
      title: title,
      description: document.getElementById("prompt-description").value.trim(),
      body: document.getElementById("prompt-body").value,
      provider: document.getElementById("prompt-provider").value,
      model: document.getElementById("prompt-model").value.trim(),
      categories: document.getElementById("prompt-categories").value.trim(),
    };
    if (payload.body.indexOf("{{transcript}}") === -1) {
      S.toast(S.t("settings.prompt_needs_placeholder"), "error");
      document.getElementById("prompt-body").focus();
      return;
    }
    try {
      await S.jsonPost("/api/prompts", payload);
      S.toast(S.t("settings.template_saved"), "ok");
      document.getElementById("prompt-form").reset();
      promptKeyTouched = false;
      loadPrompts();
    } catch (error) { S.toast(error.message, "error"); }
  });

  // -- KI-Nachbearbeitung (Modell/Provider aus den geladenen Modellen) -------
  let ppProviders = [];
  let ppDefaultProvider = "";

  function renderPostprocessModels(providerName, selected) {
    const modelSelect = document.getElementById("postprocess-model");
    if (!modelSelect) return;
    modelSelect.replaceChildren(
      S.el("option", { value: "", text: S.t("settings.postprocess_standard") })
    );
    const provider = ppProviders.find(function (item) { return item.name === providerName; });
    ((provider && provider.models) || []).forEach(function (model) {
      modelSelect.appendChild(S.el("option", {
        value: model.id,
        text: model.id + (model.installed === false ? S.t("settings.suggestion_not_installed") : ""),
      }));
    });
    const present = Array.from(modelSelect.options).some(function (option) {
      return option.value === selected;
    });
    if (selected && !present) {
      modelSelect.appendChild(S.el("option", { value: selected, text: selected }));
    }
    modelSelect.value = selected || "";
  }

  async function loadPostprocess() {
    const providerSelect = document.getElementById("postprocess-provider");
    if (!providerSelect) return;
    try {
      const data = await S.api("/api/llm/providers");
      const info = await S.api("/api/system/info");
      ppProviders = data.providers || [];
      ppDefaultProvider = data.default_provider || "";
      providerSelect.replaceChildren(
        S.el("option", { value: "", text: S.t("settings.postprocess_standard") })
      );
      ppProviders.forEach(function (provider) {
        providerSelect.appendChild(S.el("option", {
          value: provider.name,
          text: provider.name + " (" + provider.type + ")"
            + (provider.available ? "" : " – " + S.t("settings.offline")),
        }));
      });
      const cfg = info.config || {};
      const textBox = document.getElementById("postprocess-text");
      if (textBox) textBox.checked = !!cfg.stt_postprocess;
      const speakersBox = document.getElementById("postprocess-speakers");
      if (speakersBox) speakersBox.checked = !!cfg.stt_postprocess_speakers;
      const confidenceBox = document.getElementById("postprocess-confidence");
      if (confidenceBox) {
        const value = cfg.stt_postprocess_min_confidence;
        confidenceBox.value = String(value == null ? 80 : value);
      }
      const mergeConfidenceBox = document.getElementById("postprocess-merge-confidence");
      if (mergeConfidenceBox) {
        const value = cfg.stt_postprocess_merge_min_confidence;
        mergeConfidenceBox.value = String(value == null ? 92 : value);
      }
      const providerValue = cfg.stt_postprocess_provider || ppDefaultProvider || "";
      providerSelect.value = providerValue;
      renderPostprocessModels(providerValue, cfg.stt_postprocess_model || "");
    } catch (error) {
      /* Abschnitt ist optional (z. B. ohne Adminrechte im Token-Betrieb). */
    }
  }

  const postprocessForm = document.getElementById("postprocess-form");
  if (postprocessForm) {
    document.getElementById("postprocess-provider").addEventListener("change", function () {
      renderPostprocessModels(this.value, "");
    });
    postprocessForm.addEventListener("submit", async function (event) {
      event.preventDefault();
      const payload = {
        stt_postprocess: document.getElementById("postprocess-text").checked,
        stt_postprocess_speakers: document.getElementById("postprocess-speakers").checked,
        stt_postprocess_min_confidence: Number(
          document.getElementById("postprocess-confidence").value || 80
        ),
        stt_postprocess_merge_min_confidence: Number(
          document.getElementById("postprocess-merge-confidence").value || 92
        ),
        stt_postprocess_provider: document.getElementById("postprocess-provider").value,
        stt_postprocess_model: document.getElementById("postprocess-model").value,
      };
      try {
        await S.jsonPost("/api/settings", payload, "PATCH");
        S.toast(S.t("settings.postprocess_saved"), "ok");
        loadPostprocess();
      } catch (error) {
        S.toast(error.message, "error");
      }
    });
  }

  loadInfo();
  loadStt();
  loadPostprocess();
  loadProviders();
  loadProfiles();
  loadPrompts();
  pollPull();
})();
