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
  const webauthnStatus = document.getElementById("webauthn-status");
  const webauthnAdd = document.getElementById("webauthn-add");
  const webauthnList = document.getElementById("webauthn-list");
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
    const role = me.role === "admin" ? S.t("users.admin") : S.t("users.user");
    const last = me.last_login ? String(me.last_login).replace("T", " ").slice(0, 16) : "–";
    info.textContent = (me.username || "?") + " · " + role + " · " + S.t("users.last_login_prefix") + " " + last;
    await loadSecurity();
    await loadWebauthn();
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
    if (!current || !first) { S.toast(S.t("users.fill_all"), "error"); return; }
    if (first !== second) { S.toast(S.t("users.pw_mismatch"), "error"); return; }
    try {
      await S.jsonPost("/api/auth/password", {
        current_password: current,
        new_password: first,
      });
      S.toast(S.t("users.pw_changed"), "ok");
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
        const since = data.confirmed_at ? " (" + S.t("users.since") + " " + formatTime(data.confirmed_at) + ")" : "";
        totpStatusLine.textContent = S.t("users.totp_active") + since + ".";
        totpStart.classList.add("hidden");
        totpDisableOpen.classList.remove("hidden");
      } else {
        totpStatusLine.textContent = S.t("users.totp_inactive");
        totpStart.classList.remove("hidden");
        totpDisableOpen.classList.add("hidden");
      }
    } catch (error) {
      totpStatusLine.textContent = S.t("users.totp_status_failed") + ": " + error.message;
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
          text: S.t("users.qr_unavailable"),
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
      S.toast(S.t("users.code_required"), "error");
      return;
    }
    try {
      await S.jsonPost("/api/auth/totp/enable", { code: code });
      hideTotpSetup();
      S.toast(S.t("users.totp_enabled"), "ok");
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
      S.toast(S.t("users.pw_code_required"), "error");
      return;
    }
    try {
      await S.jsonPost("/api/auth/totp/disable", { password: password, code: code });
      totpDisableForm.classList.add("hidden");
      S.toast(S.t("users.totp_disabled"), "ok");
      await loadSecurity();
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  // -- Hardware-Schlüssel (FIDO2/WebAuthn) ----------------------------------
  function b64urlToBytes(value) {
    const text = String(value || "").replace(/-/g, "+").replace(/_/g, "/");
    const pad = text.length % 4 ? "=".repeat(4 - (text.length % 4)) : "";
    const binary = window.atob(text + pad);
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    return bytes;
  }

  function bytesToB64url(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = "";
    for (let index = 0; index < bytes.length; index += 1) {
      binary += String.fromCharCode(bytes[index]);
    }
    return window.btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }

  function publicKeyToJson(credential) {
    const response = credential.response || {};
    const result = {
      id: credential.id,
      rawId: bytesToB64url(credential.rawId),
      type: credential.type || "public-key",
      response: {},
    };
    ["clientDataJSON", "attestationObject", "authenticatorData", "signature"].forEach(function (name) {
      if (response[name]) result.response[name] = bytesToB64url(response[name]);
    });
    if (response.userHandle) result.response.userHandle = bytesToB64url(response.userHandle);
    return result;
  }

  function creationOptions(publicKey) {
    const options = {
      challenge: b64urlToBytes(publicKey.challenge),
      rp: publicKey.rp,
      user: {
        id: b64urlToBytes(publicKey.user.id),
        name: publicKey.user.name,
        displayName: publicKey.user.displayName || publicKey.user.name,
      },
      pubKeyCredParams: publicKey.pubKeyCredParams,
      timeout: publicKey.timeout || 60000,
    };
    if (publicKey.authenticatorSelection) {
      options.authenticatorSelection = publicKey.authenticatorSelection;
    }
    if (publicKey.excludeCredentials) {
      options.excludeCredentials = publicKey.excludeCredentials.map(function (item) {
        const descriptor = { type: item.type || "public-key", id: b64urlToBytes(item.id) };
        if (item.transports) descriptor.transports = item.transports;
        return descriptor;
      });
    }
    if (publicKey.attestation) options.attestation = publicKey.attestation;
    return options;
  }

  function supportsWebauthn() {
    return !!(window.PublicKeyCredential && navigator.credentials && navigator.credentials.create);
  }

  async function loadWebauthn() {
    if (!webauthnStatus) return;
    try {
      const data = await S.api("/api/auth/webauthn");
      renderWebauthn(data);
    } catch (error) {
      webauthnStatus.textContent = error.message;
    }
  }

  function renderWebauthn(data) {
    const items = (data && data.credentials) || [];
    webauthnStatus.textContent = items.length
      ? S.t("users.hardware") + ": " + items.length
      : S.t("users.hardware_none");
    if (webauthnAdd) webauthnAdd.disabled = !supportsWebauthn();
    webauthnList.replaceChildren();
    if (!items.length) return;
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("users.hardware") }),
      S.el("th", { text: S.t("users.hardware_registered") }),
      S.el("th", { text: S.t("users.hardware_last_used") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    items.forEach(function (item) {
      body.appendChild(S.el("tr", {},
        S.el("td", { text: item.label || "–" }),
        S.el("td", { text: formatTime(item.created_at) }),
        S.el("td", { text: formatTime(item.last_used_at) }),
        S.el("td", {}, S.el("div", { class: "row" },
          S.el("button", {
            class: "button ghost", type: "button", text: S.t("users.hardware_rename"),
            onclick: function () { renameWebauthn(item); },
          }),
          S.el("button", {
            class: "button danger", type: "button", text: S.t("common.delete"),
            onclick: function () { removeWebauthn(item); },
          })
        ))
      ));
    });
    table.appendChild(body);
    webauthnList.appendChild(table);
  }

  if (webauthnAdd) webauthnAdd.addEventListener("click", async function () {
    if (!supportsWebauthn()) {
      S.toast(S.t("users.hardware_unsupported"), "error");
      return;
    }
    const label = window.prompt(S.t("users.hardware_name_prompt"), "");
    if (label === null) return;
    try {
      const started = await S.api("/api/auth/webauthn/register/begin", { method: "POST" });
      const publicKey = (started.options && started.options.publicKey) || {};
      const credential = await navigator.credentials.create({ publicKey: creationOptions(publicKey) });
      await S.jsonPost("/api/auth/webauthn/register/finish", {
        challenge_id: started.challenge_id,
        credential: publicKeyToJson(credential),
        label: (label || "").trim(),
      });
      S.toast(S.t("users.hardware_added"), "ok");
      await loadWebauthn();
    } catch (error) {
      const message = error && error.name === "NotAllowedError"
        ? S.t("users.hardware_cancelled")
        : (error && error.message) || S.t("users.hardware_cancelled");
      S.toast(message, "error");
    }
  });

  async function renameWebauthn(item) {
    const label = window.prompt(S.t("users.hardware_name_prompt"), item.label || "");
    if (label === null || !label.trim()) return;
    try {
      await S.jsonPost("/api/auth/webauthn/" + encodeURIComponent(item.id), { label: label.trim() }, "PATCH");
      S.toast(S.t("users.hardware_renamed"), "ok");
      await loadWebauthn();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function removeWebauthn(item) {
    if (!window.confirm(S.t("users.hardware_confirm_remove").replace("{label}", item.label || ""))) return;
    try {
      await S.api("/api/auth/webauthn/" + encodeURIComponent(item.id), { method: "DELETE" });
      S.toast(S.t("users.hardware_removed"), "ok");
      await loadWebauthn();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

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
      password: S.t("users.method_password"),
      totp: S.t("users.method_totp"),
      token: S.t("users.method_token"),
      register: S.t("users.method_register"),
      webauthn: S.t("users.method_webauthn"),
      "admin-password-reset": S.t("users.method_admin_password_reset"),
      "admin-totp-reset": S.t("users.method_admin_totp_reset"),
      "admin-webauthn-reset": S.t("users.method_admin_webauthn_reset"),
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
      loginHistory.appendChild(S.el("p", { class: "muted", text: S.t("users.no_logins") }));
      return;
    }
    const pages = Math.max(1, Math.ceil(loginEvents.length / LOGINS_PER_PAGE));
    loginPage = Math.min(Math.max(0, loginPage), pages - 1);
    const slice = loginEvents.slice(loginPage * LOGINS_PER_PAGE, loginPage * LOGINS_PER_PAGE + LOGINS_PER_PAGE);

    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("users.time") }),
      S.el("th", { text: S.t("users.result") }),
      S.el("th", { text: S.t("users.client") }),
      S.el("th", { text: "IP" }),
      S.el("th", { text: S.t("users.network") }),
      S.el("th", { text: S.t("users.method") }),
      S.el("th", { text: S.t("dashboard.note") })
    )));
    const body = S.el("tbody");
    slice.forEach(function (event) {
      body.appendChild(S.el("tr", {},
        S.el("td", { text: formatTime(event.at) }),
        S.el("td", {}, S.el("span", {
          class: event.success ? "badge badge-ok" : "badge badge-error",
          text: event.success ? S.t("users.success") : S.t("users.failed"),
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
        type: "button", class: "button ghost", text: S.t("common.back"),
        disabled: loginPage === 0 ? "disabled" : null,
        onclick: function () { if (loginPage > 0) { loginPage -= 1; renderLoginPage(); } },
      }),
      S.el("span", { class: "muted", text: S.t("users.page").replace("{page}", loginPage + 1).replace("{pages}", pages) }),
      S.el("button", {
        type: "button", class: "button ghost", text: S.t("common.next"),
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
      userList.appendChild(S.el("p", { class: "muted", text: S.t("users.none") }));
      return;
    }
    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("users.col_user") }),
      S.el("th", { text: S.t("users.col_role") }),
      S.el("th", { text: S.t("users.col_status") }),
      S.el("th", { text: S.t("users.col_2fa") }),
      S.el("th", { text: S.t("users.col_last_login") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    users.forEach(function (user) {
      const isSelf = me && user.id === me.id;
      const roleSelect = S.el("select", { class: "speaker-select" },
        S.el("option", { value: "user", text: S.t("users.user") }),
        S.el("option", { value: "admin", text: S.t("users.admin") }));
      roleSelect.value = user.role;
      roleSelect.addEventListener("change", function () {
        patch(user, { role: roleSelect.value });
      });
      const actions = S.el("div", { class: "row" },
        S.el("button", {
          class: "button ghost", type: "button",
          text: user.is_active ? S.t("users.deactivate") : S.t("users.activate"),
          onclick: function () { patch(user, { is_active: !user.is_active }); },
        }),
        S.el("button", {
          class: "button ghost", type: "button", text: S.t("users.set_password"),
          onclick: function () { resetPassword(user); },
        }),
        user.totp_enabled ? S.el("button", {
          class: "button ghost", type: "button", text: S.t("users.reset_2fa"),
          onclick: function () { resetTotp(user); },
        }) : null,
        user.webauthn_count ? S.el("button", {
          class: "button ghost", type: "button", text: S.t("users.reset_hardware"),
          onclick: function () { resetHardware(user); },
        }) : null,
        S.el("button", {
          class: "button danger", type: "button", text: S.t("common.delete"),
          disabled: isSelf ? "disabled" : null,
          onclick: function () { removeUser(user); },
        })
      );
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("strong", { text: user.username }),
          isSelf ? S.el("span", { class: "muted", text: S.t("users.you") }) : null),
        S.el("td", {}, roleSelect),
        S.el("td", {}, S.el("span", {
          class: user.is_active ? "badge badge-ok" : "badge badge-error",
          text: user.is_active ? S.t("users.active") : S.t("users.inactive"),
        })),
        S.el("td", {}, S.el("span", {
          class: user.totp_enabled ? "badge badge-ok" : "badge",
          text: user.totp_enabled ? S.t("users.totp_on") : S.t("users.totp_off"),
        }), user.webauthn_count ? S.el("span", {
          class: "badge badge-ok", style: "margin-left:6px",
          text: "🔑 " + user.webauthn_count,
          title: S.t("users.hardware"),
        }) : null),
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
      S.toast(S.t("common.saved"), "ok");
      ok = true;
    } catch (error) {
      S.toast(error.message, "error");
    }
    await loadUsers();
    return ok;
  }

  async function resetPassword(user) {
    const password = window.prompt(
      S.t("users.new_password_prompt").replace("{username}", user.username)
    );
    if (!password) return;
    const ok = await patch(user, { password: password });
    if (ok) {
      S.toast(S.t("users.password_set"), "ok");
    }
  }

  async function resetTotp(user) {
    if (!window.confirm(
      S.t("users.confirm_reset_2fa").replace("{username}", user.username) + " " + S.t("users.reset_2fa_extra")
    )) return;
    const reason = window.prompt(
      S.t("users.reset_reason"),
      S.t("users.device_lost")
    );
    if (reason === null) return;
    try {
      await S.api("/api/users/" + user.id + "/totp", {
        method: "DELETE",
        headers: { "X-Smemo-Reason": (reason.trim() || "2FA-Reset") },
      });
      S.toast(S.t("users.reset_done"), "ok");
      await loadUsers();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function resetHardware(user) {
    if (!window.confirm(
      S.t("users.confirm_reset_hardware").replace("{username}", user.username) + " " + S.t("users.reset_hardware_extra")
    )) return;
    const reason = window.prompt(
      S.t("users.reset_reason"),
      S.t("users.device_lost")
    );
    if (reason === null) return;
    try {
      await S.api("/api/users/" + user.id + "/webauthn", {
        method: "DELETE",
        headers: { "X-Smemo-Reason": (reason.trim() || "Hardware-Reset") },
      });
      S.toast(S.t("users.reset_done"), "ok");
      await loadUsers();
    } catch (error) {
      S.toast(error.message, "error");
    }
  }

  async function removeUser(user) {
    if (!window.confirm(S.t("users.confirm_delete").replace("{username}", user.username))) return;
    try {
      await S.api("/api/users/" + user.id, { method: "DELETE" });
      S.toast(S.t("users.deleted"), "ok");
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
      userHint.textContent = S.t("users.new_user_required");
      return;
    }
    userHint.textContent = "";
    try {
      await S.jsonPost("/api/users", { username: username, password: password, role: role });
      S.toast(S.t("users.created"), "ok");
      userForm.reset();
      await loadUsers();
    } catch (error) {
      userHint.textContent = error.message;
    }
  });

  loadMe();
})();
