/* Konto (Passwort ändern) und Benutzerverwaltung für Admins. */
(function () {
  "use strict";
  const S = window.Smemo;
  const info = document.getElementById("account-info");
  const adminPanel = document.getElementById("admin-panel");
  const userList = document.getElementById("user-list");
  const userForm = document.getElementById("user-form");
  const userHint = document.getElementById("user-hint");
  const totpStatusLine = document.getElementById("totp-status");
  const totpStart = document.getElementById("totp-start");
  const totpDisableOpen = document.getElementById("totp-disable-open");
  const totpSetupBox = document.getElementById("totp-setup");
  const totpQr = document.getElementById("totp-qr");
  const totpSecret = document.getElementById("totp-secret");
  const totpEnableForm = document.getElementById("totp-enable-form");
  const totpDisableForm = document.getElementById("totp-disable-form");
  const loginHistory = document.getElementById("login-history");
  let me = null;

  function formatTime(value) {
    return value ? String(value).replace("T", " ").slice(0, 16) : "–";
  }

  async function loadMe() {
    const status = await S.api("/api/auth/me");
    if (!status.authenticated) {
      window.location.href = "/login?next=/users";
      return;
    }
    me = status.user || {};
    const role = me.role === "admin" ? "Administrator" : "Benutzer";
    const last = me.last_login ? String(me.last_login).replace("T", " ").slice(0, 16) : "–";
    info.textContent = (me.username || "?") + " · " + role + " · letzte Anmeldung: " + last;
    await loadSecurity();
    await loadLogins();
    if (me.role === "admin") {
      adminPanel.classList.remove("hidden");
      await loadUsers();
    }
  }

  document.getElementById("password-form").addEventListener("submit", async function (event) {
    event.preventDefault();
    const current = document.getElementById("current-password").value;
    const first = document.getElementById("new-password").value;
    const second = document.getElementById("new-password-2").value;
    if (!current || !first) { S.toast("Bitte alle Felder ausfüllen.", "error"); return; }
    if (first !== second) { S.toast("Die neuen Passwörter stimmen nicht überein.", "error"); return; }
    try {
      await S.jsonPost("/api/auth/password", {
        current_password: current,
        new_password: first,
      });
      S.toast("Passwort geändert – bitte neu anmelden.", "ok");
      window.setTimeout(function () { window.location.href = "/login"; }, 900);
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  // -- Zwei-Faktor-Authentifizierung -----------------------------------------
  async function loadSecurity() {
    try {
      const data = await S.api("/api/auth/totp");
      if (data.enabled) {
        const since = data.confirmed_at ? " (seit " + formatTime(data.confirmed_at) + ")" : "";
        totpStatusLine.textContent = "2FA ist aktiv" + since + ".";
        totpStart.classList.add("hidden");
        totpDisableOpen.classList.remove("hidden");
      } else {
        totpStatusLine.textContent = "2FA ist nicht aktiv. Einrichtung ist optional.";
        totpStart.classList.remove("hidden");
        totpDisableOpen.classList.add("hidden");
      }
    } catch (error) {
      totpStatusLine.textContent = "2FA-Status konnte nicht geladen werden: " + error.message;
    }
  }

  function hideTotpSetup() {
    totpSetupBox.classList.add("hidden");
    totpQr.replaceChildren();
    totpSecret.textContent = "";
  }

  totpStart.addEventListener("click", async function () {
    try {
      const data = await S.api("/api/auth/totp/setup", { method: "POST" });
      totpQr.replaceChildren();
      if (data.qr_svg) {
        // Vom Server erzeugtes, statisches SVG (kein Skript).
        totpQr.innerHTML = data.qr_svg;
      } else {
        totpQr.appendChild(S.el("p", {
          class: "muted",
          text: "QR-Code nicht verfügbar (Paket 'qrcode' fehlt) – Secret manuell eintragen.",
        }));
      }
      totpSecret.textContent = data.secret || "";
      document.getElementById("totp-enable-code").value = "";
      totpSetupBox.classList.remove("hidden");
      totpStart.classList.add("hidden");
      totpDisableOpen.classList.add("hidden");
      document.getElementById("totp-enable-code").focus();
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  document.getElementById("totp-cancel").addEventListener("click", function () {
    hideTotpSetup();
    loadSecurity();
  });

  totpEnableForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    const code = document.getElementById("totp-enable-code").value.trim();
    if (!/^\d{6}$/.test(code)) {
      S.toast("Bitte den 6-stelligen Code aus der App eingeben.", "error");
      return;
    }
    try {
      await S.jsonPost("/api/auth/totp/enable", { code: code });
      hideTotpSetup();
      S.toast("2FA aktiviert.", "ok");
      await loadSecurity();
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  totpDisableOpen.addEventListener("click", function () {
    totpDisableForm.classList.remove("hidden");
    document.getElementById("totp-disable-password").value = "";
    document.getElementById("totp-disable-code").value = "";
    document.getElementById("totp-disable-password").focus();
  });

  document.getElementById("totp-disable-cancel").addEventListener("click", function () {
    totpDisableForm.classList.add("hidden");
  });

  totpDisableForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    const password = document.getElementById("totp-disable-password").value;
    const code = document.getElementById("totp-disable-code").value.trim();
    if (!password || !/^\d{6}$/.test(code)) {
      S.toast("Passwort und aktuellen 2FA-Code eingeben.", "error");
      return;
    }
    try {
      await S.jsonPost("/api/auth/totp/disable", { password: password, code: code });
      totpDisableForm.classList.add("hidden");
      S.toast("2FA deaktiviert.", "ok");
      await loadSecurity();
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  async function loadLogins() {
    try {
      const data = await S.api("/api/auth/logins?limit=100");
      loginEvents = data.events || [];
      loginPage = 0;
      renderLoginPage();
    } catch (error) {
      loginHistory.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  function methodLabel(method) {
    const labels = {
      password: "Passwort",
      totp: "Passwort + 2FA",
      token: "API-Token",
      register: "Registrierung",
      "admin-password-reset": "Passwort-Reset (Admin)",
      "admin-totp-reset": "2FA-Reset (Admin)",
    };
    return labels[method] || method || "–";
  }

  function renderLoginEvents(events) {
    loginEvents = events || [];
    loginPage = 0;
    renderLoginPage();
  }

  const LOGINS_PER_PAGE = 5;
  let loginEvents = [];
  let loginPage = 0;

  function renderLoginPage() {
    loginHistory.replaceChildren();
    if (!loginEvents.length) {
      loginHistory.appendChild(S.el("p", { class: "muted", text: "Noch keine Anmeldungen protokolliert." }));
      return;
    }
    const pages = Math.max(1, Math.ceil(loginEvents.length / LOGINS_PER_PAGE));
    loginPage = Math.min(Math.max(0, loginPage), pages - 1);
    const slice = loginEvents.slice(loginPage * LOGINS_PER_PAGE, loginPage * LOGINS_PER_PAGE + LOGINS_PER_PAGE);

    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: "Zeit" }),
      S.el("th", { text: "Ergebnis" }),
      S.el("th", { text: "Client" }),
      S.el("th", { text: "IP" }),
      S.el("th", { text: "Netz" }),
      S.el("th", { text: "Methode" }),
      S.el("th", { text: "Hinweis" })
    )));
    const body = S.el("tbody");
    slice.forEach(function (event) {
      body.appendChild(S.el("tr", {},
        S.el("td", { text: formatTime(event.at) }),
        S.el("td", {}, S.el("span", {
          class: event.success ? "badge badge-ok" : "badge badge-error",
          text: event.success ? "erfolgreich" : "fehlgeschlagen",
        })),
        S.el("td", { text: event.client || "–" }),
        S.el("td", {}, S.el("code", { text: event.ip || "–" })),
        S.el("td", { text: event.scope || "–" }),
        S.el("td", { text: methodLabel(event.method) }),
        S.el("td", { class: "muted", text: event.reason || "–" })
      ));
    });
    table.appendChild(body);
    loginHistory.appendChild(table);

    const pager = S.el("div", { class: "row", style: "margin-top:8px;align-items:center;gap:8px" },
      S.el("button", {
        type: "button", class: "button ghost", text: "Zurück",
        disabled: loginPage === 0 ? "disabled" : null,
        onclick: function () { if (loginPage > 0) { loginPage -= 1; renderLoginPage(); } },
      }),
      S.el("span", { class: "muted", text: "Seite " + (loginPage + 1) + " von " + pages }),
      S.el("button", {
        type: "button", class: "button ghost", text: "Weiter",
        disabled: loginPage >= pages - 1 ? "disabled" : null,
        onclick: function () { if (loginPage < pages - 1) { loginPage += 1; renderLoginPage(); } },
      })
    );
    loginHistory.appendChild(pager);
  }

  async function loadUsers() {
    try {
      const data = await S.api("/api/users");
      renderUsers(data.users || []);
    } catch (error) {
      userList.replaceChildren(S.el("p", { class: "error-line", text: error.message }));
    }
  }

  function renderUsers(users) {
    userList.replaceChildren();
    if (!users.length) {
      userList.appendChild(S.el("p", { class: "muted", text: "Keine Benutzer." }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: "Benutzer" }),
      S.el("th", { text: "Rolle" }),
      S.el("th", { text: "Status" }),
      S.el("th", { text: "2FA" }),
      S.el("th", { text: "Letzte Anmeldung" }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    users.forEach(function (user) {
      const isSelf = me && user.id === me.id;
      const roleSelect = S.el("select", { class: "speaker-select" },
        S.el("option", { value: "user", text: "Benutzer" }),
        S.el("option", { value: "admin", text: "Administrator" }));
      roleSelect.value = user.role;
      roleSelect.addEventListener("change", function () {
        patch(user, { role: roleSelect.value });
      });
      const actions = S.el("div", { class: "row" },
        S.el("button", {
          class: "button ghost", type: "button",
          text: user.is_active ? "Deaktivieren" : "Aktivieren",
          onclick: function () { patch(user, { is_active: !user.is_active }); },
        }),
        S.el("button", {
          class: "button ghost", type: "button", text: "Passwort setzen",
          onclick: function () { resetPassword(user); },
        }),
        user.totp_enabled ? S.el("button", {
          class: "button ghost", type: "button", text: "2FA zurücksetzen",
          onclick: function () { resetTotp(user); },
        }) : null,
        S.el("button", {
          class: "button danger", type: "button", text: "Löschen",
          disabled: isSelf ? "disabled" : null,
          onclick: function () { removeUser(user); },
        })
      );
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("strong", { text: user.username }),
          isSelf ? S.el("span", { class: "muted", text: " (du)" }) : null),
        S.el("td", {}, roleSelect),
        S.el("td", {}, S.el("span", {
          class: user.is_active ? "badge badge-ok" : "badge badge-error",
          text: user.is_active ? "aktiv" : "deaktiviert",
        })),
        S.el("td", {}, S.el("span", {
          class: user.totp_enabled ? "badge badge-ok" : "badge",
          text: user.totp_enabled ? "aktiv" : "aus",
        })),
        S.el("td", { text: (user.last_login || "").replace("T", " ").slice(0, 16) || "–" }),
        S.el("td", {}, actions)
      ));
    });
    table.appendChild(body);
    userList.appendChild(table);
  }

  async function patch(user, payload) {
    let ok = false;
    try {
      await S.jsonPost("/api/users/" + user.id, payload, "PATCH");
      S.toast("Gespeichert.", "ok");
      ok = true;
    } catch (error) {
      S.toast(error.message, "error");
    }
    await loadUsers();
    return ok;
  }

  async function resetPassword(user) {
    const password = window.prompt(
      "Neues Startpasswort für '" + user.username + "' (mindestens 10 Zeichen):"
    );
    if (!password) return;
    const ok = await patch(user, { password: password });
    if (ok) {
      S.toast("Passwort gesetzt – beim nächsten Login muss es geändert werden.", "ok");
    }
  }

  async function resetTotp(user) {
    if (!window.confirm(
      "2FA für '" + user.username + "' wirklich zurücksetzen? " +
      "Der Benutzer kann sich danach nur mit Passwort anmelden."
    )) return;
    const reason = window.prompt(
      "Grund für den 2FA-Reset (wird protokolliert):",
      "Gerät verloren"
    );
    if (reason === null) return;
    try {
      await S.api("/api/users/" + user.id + "/totp", {
        method: "DELETE",
        headers: { "X-Smemo-Reason": (reason.trim() || "2FA-Reset") },
      });
      S.toast("2FA zurückgesetzt.", "ok");
      await loadUsers();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function removeUser(user) {
    if (!window.confirm("Benutzer '" + user.username + "' wirklich löschen?")) return;
    try {
      await S.api("/api/users/" + user.id, { method: "DELETE" });
      S.toast("Benutzer gelöscht.", "ok");
      await loadUsers();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  userForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    const username = document.getElementById("new-username").value.trim();
    const password = document.getElementById("new-user-password").value;
    const role = document.getElementById("new-user-role").value;
    if (!username || !password) {
      userHint.textContent = "Benutzername und Startpasswort angeben.";
      return;
    }
    userHint.textContent = "";
    try {
      await S.jsonPost("/api/users", { username: username, password: password, role: role });
      S.toast("Benutzer angelegt.", "ok");
      userForm.reset();
      await loadUsers();
    } catch (error) {
      userHint.textContent = error.message;
    }
  });

  loadMe();
})();
