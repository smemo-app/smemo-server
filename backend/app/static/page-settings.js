/* Einstellungen: Systemstatus, Stimmprofile, Prompt-Templates. */
(function () {
  "use strict";
  const S = window.Smemo;

  function statusCard(title, name, available, detail) {
    return S.el("div", { class: "status-card" },
      S.el("strong", { text: title }),
      S.el("span", {
        class: available ? "badge badge-ok" : "badge badge-warn",
        text: available ? "verfügbar: " + name : "nicht verfügbar",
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
        statusCard("Speech-to-Text", engines.stt ? engines.stt.name : "-",
          engines.stt && engines.stt.available, engines.stt && engines.stt.detail),
        statusCard("Sprechertrennung", engines.diarization ? engines.diarization.name : "-",
          engines.diarization && engines.diarization.available, engines.diarization && engines.diarization.detail),
        statusCard("Stimm-Embeddings", engines.embedding ? engines.embedding.name : "-",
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
      const badge = document.getElementById("status-badge");
      if (badge) {
        badge.textContent = info.llm.available ? "LLM bereit" : "LLM offline";
        badge.className = info.llm.available ? "badge badge-ok" : "badge badge-warn";
      }
    } catch (error) {
      container.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  async function loadProfiles() {
    const container = document.getElementById("profile-list");
    try {
      const data = await S.api("/api/profiles");
      container.replaceChildren();
      const profiles = data.profiles || [];
      if (!profiles.length) {
        container.appendChild(S.el("p", { class: "muted", text: "Keine Profile angelegt." }));
        return;
      }
      const table = S.el("table");
      table.appendChild(S.el("thead", {}, S.el("tr", {},
        S.el("th", { text: "Name" }),
        S.el("th", { text: "Material" }),
        S.el("th", { text: "Angelegt" }),
        S.el("th", { text: "" })
      )));
      const body = S.el("tbody");
      profiles.forEach(function (profile) {
        body.appendChild(S.el("tr", {},
          S.el("td", { text: profile.name }),
          S.el("td", { text: Math.round(profile.sample_seconds || 0) + " s" }),
          S.el("td", { text: (profile.created_at || "").replace("T", " ").slice(0, 16) }),
          S.el("td", {}, S.el("button", {
            class: "button danger", type: "button", text: "Löschen",
            onclick: async function () {
              if (!window.confirm("Profil löschen?")) return;
              try {
                await S.api("/api/profiles/" + profile.id, { method: "DELETE" });
                S.toast("Profil gelöscht.", "ok");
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

  async function loadProviders() {
    const select = document.getElementById("prompt-provider");
    const list = document.getElementById("prompt-model-list");
    try {
      const data = await S.api("/api/llm/providers");
      providerData = data.providers || [];
      select.replaceChildren(S.el("option", { value: "", text: "Standard-Provider" }));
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
              + (model.installed === false ? " · Vorschlag (nicht installiert)" : ""),
          }));
        });
      });
      renderProviderStatus();
    } catch (error) {
      document.getElementById("engine-list").appendChild(
        S.el("p", { class: "error-line", text: "LLM-Provider: " + error.message })
      );
    }
  }

  function renderProviderStatus() {
    const container = document.getElementById("llm-provider-list");
    if (!container) return;
    container.replaceChildren();
    if (!providerData.length) {
      container.appendChild(S.el("p", { class: "muted", text: "Keine LLM-Provider konfiguriert." }));
      return;
    }
    providerData.forEach(function (provider) {
      const details = S.el("details", { class: "details" });
      details.appendChild(S.el("summary", {}, 
        S.el("strong", { text: provider.name + " · " + provider.type }),
        S.el("span", {
          class: provider.available ? "badge badge-ok" : "badge badge-warn",
          text: provider.available ? "verfügbar" : "offline",
        }),
        S.el("span", { class: "muted", text: "  " + (provider.url || "") })
      ));
      if (provider.detail) {
        details.appendChild(S.el("p", { class: "muted", text: provider.detail }));
      }
      if ((provider.models || []).length) {
        const table = S.el("table");
        table.appendChild(S.el("thead", {}, S.el("tr", {},
          S.el("th", { text: "Modell" }),
          S.el("th", { text: "Stärke" }),
          S.el("th", { text: "Hinweis" })
        )));
        const body = S.el("tbody");
        provider.models.forEach(function (model) {
          const note = (model.note || "")
            + (model.installed === false ? " · Vorschlag, nicht installiert" : "");
          body.appendChild(S.el("tr", {},
            S.el("td", {}, S.el("code", { text: model.id })),
            S.el("td", { text: model.strength || "unbekannt" }),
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
        S.el("th", { text: "Key" }),
        S.el("th", { text: "Titel" }),
        S.el("th", { text: "Provider" }),
        S.el("th", { text: "Modell" }),
        S.el("th", { text: "Kategorien" }),
        S.el("th", { text: "Art" }),
        S.el("th", { text: "" })
      )));
      const body = S.el("tbody");
      (data.prompts || []).forEach(function (prompt) {
        const actions = prompt.source === "custom"
          ? S.el("button", {
              class: "button danger", type: "button", text: "Löschen",
              onclick: async function () {
                if (!window.confirm("Template löschen?")) return;
                try {
                  await S.api("/api/prompts/" + prompt.key, { method: "DELETE" });
                  S.toast("Template gelöscht.", "ok");
                  loadPrompts();
                } catch (error) { S.toast(error.message, "error"); }
              },
            })
          : S.el("span", { class: "muted", text: "–" });
        const categories = (prompt.categories || []).join(", ");
        body.appendChild(S.el("tr", {},
          S.el("td", {}, S.el("code", { text: prompt.key })),
          S.el("td", { text: prompt.title }),
          S.el("td", { class: "muted", text: prompt.provider || "Standard" }),
          S.el("td", { class: "muted", text: prompt.model || "Standard" }),
          S.el("td", { class: "muted", text: categories || "–" }),
          S.el("td", { text: prompt.source === "custom" ? "eigenes" : "eingebaut" }),
          S.el("td", {}, actions)
        ));
      });
      table.appendChild(body);
      container.appendChild(table);
    } catch (error) {
      container.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  document.getElementById("info-refresh").addEventListener("click", loadInfo);

  document.getElementById("profile-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const name = document.getElementById("profile-name").value.trim();
    const file = document.getElementById("profile-file").files[0];
    if (!name || !file) { S.toast("Name und Sprachprobe sind nötig.", "error"); return; }
    const data = new FormData();
    data.append("name", name);
    data.append("file", file);
    try {
      await S.api("/api/profiles", { method: "POST", body: data });
      S.toast("Profil angelegt.", "ok");
      document.getElementById("profile-form").reset();
      loadProfiles();
    } catch (error) { S.toast(error.message, "error"); }
  });

  document.getElementById("prompt-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const payload = {
      key: document.getElementById("prompt-key").value.trim(),
      title: document.getElementById("prompt-title").value.trim(),
      description: document.getElementById("prompt-description").value.trim(),
      body: document.getElementById("prompt-body").value,
      provider: document.getElementById("prompt-provider").value,
      model: document.getElementById("prompt-model").value.trim(),
      categories: document.getElementById("prompt-categories").value.trim(),
    };
    try {
      await S.jsonPost("/api/prompts", payload);
      S.toast("Template gespeichert.", "ok");
      document.getElementById("prompt-form").reset();
      loadPrompts();
    } catch (error) { S.toast(error.message, "error"); }
  });

  loadInfo();
  loadProviders();
  loadProfiles();
  loadPrompts();
})();
