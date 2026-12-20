/* Smemo UI-Helfer (shared). CSP-konform: keine Inline-Skripte, kein eval. */
(function () {
  "use strict";

  const STATUS_LABELS = {
    uploaded: "hochgeladen",
    capturing: "Aufnahme läuft",
    queued: "Warteschlange",
    preparing: "Audio vorbereiten",
    transcribing: "Transkription",
    diarizing: "Sprechererkennung",
    analyzing: "KI-Auswertung",
    completed: "fertig",
    failed: "Fehler",
  };

  const ACTIVE = new Set(["queued", "preparing", "transcribing", "diarizing", "analyzing", "capturing"]);

  // Übersetzungen (aus /api/i18n); Fallback bleibt der deutsche Text.
  const DICT = {};
  function t(key, fallback) {
    return DICT[key] !== undefined ? DICT[key] : (fallback !== undefined ? fallback : key);
  }

  // Setzt Styles über die CSSOM (element.style) statt über ein style-Attribut.
  // Ein per setAttribute gesetztes style-Attribut wird von der CSP
  // ("style-src 'self'", ohne 'unsafe-inline') blockiert – dann blieben z. B.
  // die Baum-Einrückung und Fortschrittsbalken unsichtbar.
  function applyStyle(node, value) {
    if (!value) return;
    if (typeof value === "string") {
      value.split(";").forEach(function (declaration) {
        const index = declaration.indexOf(":");
        if (index === -1) return;
        const property = declaration.slice(0, index).trim();
        const setting = declaration.slice(index + 1).trim();
        if (property) node.style.setProperty(property, setting);
      });
    } else if (typeof value === "object") {
      Object.keys(value).forEach(function (property) {
        // camelCase (paddingLeft) direkt setzen, CSS-Namen via setProperty.
        if (/[A-Z]/.test(property)) node.style[property] = String(value[property]);
        else node.style.setProperty(property, String(value[property]));
      });
    }
  }

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs || {})) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key === "html") node.innerHTML = value;
      else if (key === "dataset") Object.assign(node.dataset, value);
      else if (key === "style") applyStyle(node, value);
      else if (key.startsWith("on") && typeof value === "function") {
        node.addEventListener(key.slice(2).toLowerCase(), value);
      } else node.setAttribute(key, value);
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  function csrfToken() {
    const match = document.cookie.match(/(?:^|;\s*)smemo_csrf=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  // Ein-/Ausklapp-Zustand als Cookie (wie Sprache/Theme; serverseitig sichtbar
  // und pro Browser dauerhaft). Ein JSON-Objekt {schlüssel: 1}.
  const COLLAPSE_COOKIE = "smemo_collapse";
  function readCollapseState() {
    const match = document.cookie.match(/(?:^|;\s*)smemo_collapse=([^;]*)/);
    if (!match) return {};
    try {
      const parsed = JSON.parse(decodeURIComponent(match[1]));
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (error) {
      return {};
    }
  }
  function writeCollapseState(state) {
    let value = "{}";
    try {
      value = encodeURIComponent(JSON.stringify(state));
    } catch (error) {
      value = "{}";
    }
    document.cookie =
      COLLAPSE_COOKIE + "=" + value + "; path=/; max-age=31536000; SameSite=Lax";
  }
  function getCollapse(key) {
    return !!readCollapseState()[key];
  }
  function setCollapse(key, collapsed) {
    const state = readCollapseState();
    if (collapsed) state[key] = 1;
    else delete state[key];
    writeCollapseState(state);
  }

  function setTheme(value) {
    const theme = ["system", "light", "dark"].indexOf(value) === -1 ? "system" : value;
    document.documentElement.dataset.theme = theme;
    document.cookie =
      "smemo_theme=" + theme + "; path=/; max-age=31536000; SameSite=Lax";
  }

  async function api(path, options) {
    const init = Object.assign({ credentials: "same-origin" }, options || {});
    const method = String(init.method || "GET").toUpperCase();
    // CSRF-Schutz: Bei Cookie-Anmeldung muss der Header bei schreibenden
    // Anfragen mitgeschickt werden (Double-Submit-Token).
    if (method !== "GET" && method !== "HEAD" && method !== "OPTIONS") {
      const token = csrfToken();
      if (token) {
        init.headers = Object.assign({}, init.headers || {}, { "X-CSRF-Token": token });
      }
    }
    const response = await fetch(path, init);
    let finalResponse = response;
    // Admin-Zugriff auf fremde Daten: Server verlangt eine Begründung im Header.
    // Einmal nachfragen und mit X-Smemo-Reason erneut senden (wird auditiert).
    if (response.status === 400) {
      const payload = await response.clone().json().catch(function () { return null; });
      const detail = payload && payload.detail;
      if (typeof detail === "string" && detail.indexOf("X-Smemo-Reason") !== -1) {
        const reason = window.prompt(
          t("common.reason_prompt", "Admin-Zugriff auf fremde Daten – Begründung (wird audit-protokolliert):"),
          ""
        );
        if (reason && reason.trim().length >= 3) {
          // Cookie, damit auch <audio>/Downloads ohne Header die Begründung tragen.
          document.cookie =
            "smemo_reason=" + encodeURIComponent(reason.trim()) +
            "; path=/; SameSite=Strict";
          init.headers = Object.assign({}, init.headers || {}, {
            "X-Smemo-Reason": reason.trim(),
          });
          finalResponse = await fetch(path, init);
        }
      }
    }
    if (finalResponse.status === 401) {
      // Auf der Login-Seite (und bei Auth-Aufrufen) darf ein 401 NICHT
      // weiterleiten: Sonst verschwindet die Fehlermeldung, das 2FA-Feld
      // erscheint nie und man landet in einer Reload-Schleife.
      const cleanPath = String(path || "").split("?")[0];
      const isAuthCall =
        cleanPath === "/api/auth/login" ||
        cleanPath === "/api/auth/status" ||
        cleanPath === "/api/auth/me" ||
        cleanPath === "/api/auth/logout";
      if (!isAuthCall && window.location.pathname !== "/login") {
        const next = encodeURIComponent(window.location.pathname + window.location.search);
        window.location.href = "/login?next=" + next;
        throw new Error("Anmeldung erforderlich");
      }
      // Fehler an den Aufrufer geben (Login-Seite zeigt ihn an).
    }
    if (finalResponse.status === 204) return null;
    const contentType = finalResponse.headers.get("content-type") || "";
    const isJson = contentType.indexOf("application/json") !== -1;
    const body = isJson ? await finalResponse.json() : await finalResponse.text();
    if (!finalResponse.ok) {
      const detail = body && body.detail ? body.detail : typeof body === "string" && body ? body : "Unbekannter Fehler";
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return body;
  }

  function jsonPost(path, payload, method) {
    return api(path, {
      method: method || "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload || {}),
    });
  }

  let toastTimer = null;
  function toast(message, kind) {
    const node = document.getElementById("toast");
    if (!node) return;
    node.textContent = message;
    node.className = "toast" + (kind ? " " + kind : "");
    if (toastTimer) window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(function () {
      node.className = "toast hidden";
    }, 6000);
  }

  function pad(value) {
    return String(value).padStart(2, "0");
  }

  function formatTimestamp(ms) {
    const total = Math.max(0, Math.round((ms || 0) / 1000));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    return hours ? pad(hours) + ":" + pad(minutes) + ":" + pad(seconds) : pad(minutes) + ":" + pad(seconds);
  }

  function formatDuration(ms) {
    const total = Math.max(0, Math.round((ms || 0) / 1000));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    if (hours) return hours + " h " + pad(minutes) + " min";
    if (minutes) return minutes + " min " + pad(seconds) + " s";
    return seconds + " s";
  }

  function statusLabel(status) {
    return t("status." + status, STATUS_LABELS[status] || status || "unbekannt");
  }

  function badgeClass(status) {
    if (status === "completed") return "badge badge-ok";
    if (status === "failed") return "badge badge-error";
    if (ACTIVE.has(status)) return "badge badge-warn";
    return "badge";
  }

  function isActive(status) {
    return ACTIVE.has(status);
  }

  function escapeHtml(text) {
    return String(text === null || text === undefined ? "" : text)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderInline(text) {
    return escapeHtml(text)
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/`([^`]+)`/g, "<code>$1</code>");
  }

  function renderMarkdown(source) {
    const container = document.createElement("div");
    container.className = "analysis-body";
    const lines = String(source || "").split(/\r?\n/);
    let listEl = null;
    let listKind = "";
    let paragraph = [];

    function resetList() {
      listEl = null;
      listKind = "";
    }

    function flushParagraph() {
      if (!paragraph.length) return;
      const p = document.createElement("p");
      p.innerHTML = renderInline(paragraph.join(" "));
      container.appendChild(p);
      paragraph = [];
    }

    for (let index = 0; index < lines.length; index += 1) {
      const line = lines[index].replace(/\s+$/, "");
      const trimmed = line.trim();

      if (!trimmed) {
        flushParagraph();
        resetList();
        continue;
      }

      let match = trimmed.match(/^(#{1,4})\s+(.*)$/);
      if (match) {
        flushParagraph();
        resetList();
        const level = Math.min(6, match[1].length + 2);
        const heading = document.createElement("h" + level);
        heading.innerHTML = renderInline(match[2]);
        container.appendChild(heading);
        continue;
      }

      if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
        flushParagraph();
        resetList();
        container.appendChild(document.createElement("hr"));
        continue;
      }

      if (trimmed.charAt(0) === "|") {
        flushParagraph();
        resetList();
        const rows = [];
        while (index < lines.length && lines[index].trim().charAt(0) === "|") {
          const cells = lines[index].trim().replace(/^\|/, "").replace(/\|$/, "").split("|");
          if (!cells.every(function (cell) { return /^:?-{2,}:?$/.test(cell.trim()); })) rows.push(cells);
          index += 1;
        }
        index -= 1;
        if (rows.length) {
          const table = document.createElement("table");
          rows.forEach(function (cells, rowIndex) {
            const tr = document.createElement("tr");
            cells.forEach(function (cell) {
              const td = document.createElement(rowIndex === 0 ? "th" : "td");
              td.innerHTML = renderInline(cell.trim());
              tr.appendChild(td);
            });
            table.appendChild(tr);
          });
          container.appendChild(table);
        }
        continue;
      }

      match = trimmed.match(/^[-*]\s+\[( |x|X)\]\s+(.*)$/);
      if (match) {
        flushParagraph();
        if (!listEl || listKind !== "check") {
          listEl = document.createElement("ul");
          listEl.className = "md-checklist";
          listKind = "check";
          container.appendChild(listEl);
        }
        const item = document.createElement("li");
        item.innerHTML = (match[1] === " " ? "&#9744; " : "&#9745; ") + renderInline(match[2]);
        listEl.appendChild(item);
        continue;
      }

      match = trimmed.match(/^[-*]\s+(.*)$/);
      if (match) {
        flushParagraph();
        if (!listEl || listKind !== "bullet") {
          listEl = document.createElement("ul");
          listKind = "bullet";
          container.appendChild(listEl);
        }
        const item = document.createElement("li");
        item.innerHTML = renderInline(match[1]);
        listEl.appendChild(item);
        continue;
      }

      match = trimmed.match(/^\d+[.)]\s+(.*)$/);
      if (match) {
        flushParagraph();
        if (!listEl || listKind !== "ordered") {
          listEl = document.createElement("ol");
          listKind = "ordered";
          container.appendChild(listEl);
        }
        const item = document.createElement("li");
        item.innerHTML = renderInline(match[1]);
        listEl.appendChild(item);
        continue;
      }

      paragraph.push(trimmed);
    }

    flushParagraph();
    return container;
  }

  async function initAuthUi() {
    try {
      const status = await api("/api/auth/me");
      const loginLink = document.getElementById("login-link");
      const userLabel = document.getElementById("user-label");
      const logoutButton = document.getElementById("logout-button");
      const usersLink = document.getElementById("users-link");
      const userMenu = document.getElementById("user-menu");
      if (!status.authenticated) {
        if (loginLink) loginLink.classList.remove("hidden");
        return;
      }
      if (loginLink) loginLink.classList.add("hidden");
      const user = status.user || {};
      const name = user.username || "";
      const label = name && name !== "(token)" ? name : t("nav.account", "Konto");
      if (userLabel) userLabel.textContent = label;
      // Eigenes Konto/Einstellungen hängen als Menü am Benutzernamen.
      if (userMenu) userMenu.classList.remove("hidden");
      if (usersLink) {
        usersLink.classList.remove("hidden");
        // Admins landen direkt in der Benutzerverwaltung, alle anderen im Konto.
        usersLink.textContent = user.role === "admin" ? t("nav.users", "Benutzer") : t("nav.account", "Konto");
      }
      // Einstellungen/Systemstatus und Logs nur für Admins
      // (im Token-Betrieb ohne Rollen: alle).
      const isAdmin = user.role === "admin" || status.multi_user === false;
      [
        document.getElementById("settings-link"),
        document.getElementById("settings-footer-link"),
        document.getElementById("user-menu-settings"),
        document.getElementById("logs-link"),
        document.getElementById("dashboard-link"),
        document.getElementById("control-link"),
        document.getElementById("people-link"),
      ].forEach(function (element) {
        if (element) element.classList.toggle("hidden", !isAdmin);
      });
      // Erweiterte STT-Vorgabe (Debug/Test) – immer sichtbar/verwendbar für
      // Admins, für normale Konten ausgeblendet.
      const sttDetails = document.getElementById("stt-details");
      if (sttDetails) sttDetails.classList.toggle("hidden", !isAdmin);
      if (logoutButton) logoutButton.classList.remove("hidden");
    } catch (error) {
      /* Statusanzeige ist optional */
    }
  }

  async function logout() {
    try {
      await api("/api/auth/logout", { method: "POST" });
    } catch (error) {
      /* Abmelden darf nicht blockieren */
    }
    // Admin-Begründung nicht über die Sitzung hinaus behalten.
    document.cookie = "smemo_reason=; Max-Age=0; path=/; SameSite=Strict";
    window.location.href = "/login";
  }

  // Menü am Benutzernamen: Klick öffnet Konto/Einstellungen + Abmelden.
  function setupUserMenu() {
    const menu = document.getElementById("user-menu");
    const toggle = document.getElementById("user-menu-toggle");
    const list = document.getElementById("user-menu-list");
    if (!menu || !toggle || !list) return;
    function close() {
      list.classList.add("hidden");
      toggle.setAttribute("aria-expanded", "false");
    }
    toggle.addEventListener("click", function (event) {
      event.stopPropagation();
      const nowHidden = list.classList.toggle("hidden");
      toggle.setAttribute("aria-expanded", nowHidden ? "false" : "true");
    });
    document.addEventListener("click", function (event) {
      if (!menu.contains(event.target)) close();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") close();
    });
  }

  async function initModule() {
    // Übersetzungen ZUERST laden: sonst liefert t("nav.users") beim Aufbau der
    // Navigation den rohen Schlüssel ("nav.users") statt des Textes.
    try {
      const response = await fetch("/api/i18n");
      const data = await response.json();
      if (data && data.t) Object.assign(DICT, data.t);
    } catch (error) {
      /* Fallback: deutscher Text */
    }
    initAuthUi();
    setupUserMenu();
    const button = document.getElementById("logout-button");
    if (button) button.addEventListener("click", logout);
    const langSelect = document.getElementById("lang-select");
    if (langSelect) {
      langSelect.addEventListener("change", function () {
        const next = encodeURIComponent(window.location.pathname + window.location.search);
        window.location.href = "/lang/" + langSelect.value + "?next=" + next;
      });
    }
    const themeSelect = document.getElementById("theme-select");
    if (themeSelect) {
      themeSelect.addEventListener("change", function () {
        setTheme(themeSelect.value);
      });
    }
    // Anmelde- und Gerätebestätigungsseite müssen immer sichtbar bleiben
    // (kein Ein-/Ausklappen des Dialogs). Ein alter Ein-/Ausklapp-Zustand aus
    // dem Cookie (aus einer früheren Version) wird hier zusätzlich aufgehoben.
    const fixedPage = document.body.dataset.page;
    if (fixedPage === "login" || fixedPage === "device") {
      document.querySelectorAll(".login-panel").forEach(expandPanel);
      return;
    }
    // Abschnitte standardmäßig ein-/ausklappbar machen (nicht auf der Chat-Seite:
    // dort nur bei aktivem Chat sinnvoll – siehe page-chat.js).
    document.querySelectorAll("section.panel").forEach(function (section) {
      if (document.body.dataset.page === "chat") return;
      // Anmelde-/Gerätebestätigungs-Dialoge nie einklappen.
      if (section.classList.contains("login-panel")) return;
      const header = section.querySelector(".panel-head") || section.querySelector("h1, h2, h3");
      makeCollapsible(section, header);
    });
  }

  // Hebt ein versehentlich eingeklapptes Panel wieder auf (Body auspacken,
  // Klassen/Toggle entfernen). Wird für Login- und Gerätebestätigungsseite
  // genutzt, damit dort immer alles sichtbar ist.
  function expandPanel(container) {
    if (!container) return;
    container.classList.remove("collapsed", "collapsible");
    delete container.dataset.collapsible;
    delete container.dataset.collapseKey;
    const body = container.querySelector(".collapsible-body");
    if (body) {
      while (body.firstChild) container.insertBefore(body.firstChild, body);
      body.remove();
    }
    Array.prototype.slice
      .call(container.querySelectorAll(".collapse-toggle"))
      .forEach(function (toggle) {
        toggle.remove();
      });
  }

  // Macht einen Container über einen Header ein-/ausklappbar (Pfeil oben rechts).
  // Der Zustand wird pro Container-Schlüssel im Cookie gespeichert.
  function makeCollapsible(container, header) {
    if (!container || !header || container.dataset.collapsible === "1") return;
    container.dataset.collapsible = "1";
    const body = document.createElement("div");
    body.className = "collapsible-body";
    Array.prototype.slice.call(container.children).forEach(function (child) {
      if (child !== header && !child.classList.contains("collapse-toggle")) body.appendChild(child);
    });
    const page = document.body.dataset.page || "";
    const headingText = (header.textContent || "").trim().slice(0, 40);
    const key = container.dataset.collapseKey || (page + ":" + (container.id || headingText));
    container.dataset.collapseKey = key;
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "collapse-toggle";
    toggle.title = "Ein-/Ausklappen";
    toggle.setAttribute("aria-label", "Ein-/Ausklappen");
    const startCollapsed = getCollapse(key);
    toggle.textContent = startCollapsed ? "\u25b8" : "\u25be";
    toggle.setAttribute("aria-expanded", startCollapsed ? "false" : "true");
    toggle.addEventListener("click", function (event) {
      event.stopPropagation();
      const collapsed = container.classList.toggle("collapsed");
      toggle.textContent = collapsed ? "\u25b8" : "\u25be";
      toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
      setCollapse(key, collapsed);
    });
    header.classList.add("collapsible-header");
    header.appendChild(toggle);
    container.appendChild(body);
    container.classList.add("collapsible");
    if (startCollapsed) container.classList.add("collapsed");
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initModule);
  } else {
    initModule();
  }

  function tagStyle() {
    // Tags haben keine Farbe mehr – die Darstellung kommt aus der CSS-Klasse .tag.
    return "";
  }

  window.Smemo = {
    el: el,
    api: api,
    jsonPost: jsonPost,
    toast: toast,
    formatTimestamp: formatTimestamp,
    formatDuration: formatDuration,
    statusLabel: statusLabel,
    badgeClass: badgeClass,
    isActive: isActive,
    escapeHtml: escapeHtml,
    renderMarkdown: renderMarkdown,
    makeCollapsible: makeCollapsible,
    getCollapse: getCollapse,
    setCollapse: setCollapse,
    setTheme: setTheme,
    t: t,
    tagStyle: tagStyle,
    lang: function () { return document.body.dataset.lang || "de"; },
  };
})();
