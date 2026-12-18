/* Betriebs-Dashboard (Plan 08). */
(function () {
  "use strict";
  const S = window.Smemo;
  const cards = document.getElementById("dash-cards");
  const storageBox = document.getElementById("dash-storage");
  const modelsBox = document.getElementById("dash-models");
  const eventsBox = document.getElementById("dash-events");
  const refresh = document.getElementById("dash-refresh");
  if (!cards) return;
  let timer = null;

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

  async function load() {
    try {
      const data = await S.api("/api/dashboard");
      render(data);
    } catch (error) {
      cards.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    } finally {
      timer = window.setTimeout(load, 10000);
    }
  }

  if (refresh) refresh.addEventListener("click", function () {
    if (timer) window.clearTimeout(timer);
    load();
  });
  load();
})();
