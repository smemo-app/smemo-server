/* Konto (Passwort, 2FA, Hardware-Schlüssel/Passkeys) + Benutzerverwaltung. */
(function () {
  "use strict";
  const S = window.Smemo;
  const info = document.getElementById("account-info");
  const adminPanel = document.getElementById("admin-panel");
  const userList = document.getElementById("user-list");
  const userForm = document.getElementById("user-form");
  const userHint = document.getElementById("user-hint");
  const passwordForm = document.getElementById("password-form");
  const passwordlessDisableForm = document.getElementById("passwordless-disable-form");
  const totpActions = document.getElementById("totp-actions");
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
  const webauthnForm = document.getElementById("webauthn-form");
  const webauthnUsage = document.getElementById("webauthn-usage");
  const webauthnUsageField = document.getElementById("webauthn-usage-field");
  const webauthnLabel = document.getElementById("webauthn-label");
  const webauthnPasswordField = document.getElementById("webauthn-password-field");
  const webauthnPassword = document.getElementById("webauthn-password");
  const webauthnTotpField = document.getElementById("webauthn-totp-field");
  const webauthnTotp = document.getElementById("webauthn-totp");
  const webauthnWarning = document.getElementById("webauthn-warning");
  let me = null;

  function formatTime(value) {
    return value ? String(value).replace("T", " ").slice(0, 16) : "–";
  }

  function usageLabel(usage) {
    if (usage === "passwordless") return S.t("users.hardware_usage_passwordless");
    return S.t("users.hardware_usage_2fa");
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
    applyModeUi();
    await loadSecurity();
    await loadWebauthn();
    await loadLogins();
    if (me.role === "admin") {
      adminPanel.classList.remove("hidden");
      await loadUsers();
    }
  }

  function applyModeUi() {
    const passwordless = me && me.auth_mode === "passwordless";
    if (passwordForm) passwordForm.classList.toggle("hidden", passwordless);
    if (passwordlessDisableForm) passwordlessDisableForm.classList.toggle("hidden", !passwordless);
    if (totpActions) totpActions.classList.toggle("hidden", passwordless);
    if (passwordless) {
      hideTotpSetup();
      if (totpDisableForm) totpDisableForm.classList.add("hidden");
    }
    if (webauthnUsage) {
      if (passwordless) {
        webauthnUsage.value = "passwordless";
        webauthnUsage.disabled = true;
        if (webauthnUsageField) webauthnUsageField.classList.add("hidden");
      } else {
        webauthnUsage.disabled = false;
        if (webauthnUsageField) webauthnUsageField.classList.remove("hidden");
      }
    }
    if (webauthnPasswordField) webauthnPasswordField.classList.toggle("hidden", passwordless);
    if (webauthnTotpField) {
      webauthnTotpField.classList.toggle("hidden", passwordless || !(me && me.totp_enabled));
    }
    updateWebauthnWarning();
  }

  function updateWebauthnWarning() {
    if (!webauthnWarning || !webauthnUsage) return;
    webauthnWarning.classList.toggle("hidden", webauthnUsage.value !== "passwordless");
  }

  if (webauthnUsage) webauthnUsage.addEventListener("change", updateWebauthnWarning);

  // -- Passwort ändern / Passwortlos deaktivieren ----------------------------
  if (passwordForm) passwordForm.addEventListener("submit", async function (event) {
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

  if (passwordlessDisableForm) passwordlessDisableForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    const password = document.getElementById("passwordless-disable-password").value;
    if (!password) { S.toast(S.t("users.fill_all"), "error"); return; }
    const keep = !!(document.getElementById("passwordless-keep-keys") || {}).checked;
    try {
      await S.jsonPost("/api/auth/passwordless/disable", {
        new_password: password,
        keep_as_second_factor: keep,
      });
      S.toast(S.t("users.passwordless_disabled"), "ok");
      window.setTimeout(function () { window.location.href = "/login"; }, 1200);
    } catch (error) {
      S.toast(error.message, "error");
    }
  });

  // -- Zwei-Faktor-Authentifizierung -----------------------------------------
  async function loadSecurity() {
    try {
      const data = await S.api("/api/auth/totp");
      if (me && me.auth_mode === "passwordless") {
        totpStatusLine.textContent = S.t("users.passwordless_active");
        totpStart.classList.add("hidden");
        totpDisableOpen.classList.add("hidden");
        return;
      }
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
      S.el("th", { text: S.t("users.hardware_usage") }),
      S.el("th", { text: S.t("users.hardware_registered") }),
      S.el("th", { text: S.t("users.hardware_last_used") }),
      S.el("th", { text: "" })
    )));
    const body = S.el("tbody");
    items.forEach(function (item) {
      body.appendChild(S.el("tr", {},
        S.el("td", { text: item.label || "–" }),
        S.el("td", {}, S.el("span", {
          class: item.usage === "passwordless" ? "badge badge-ok" : "badge",
          text: usageLabel(item.usage),
        })),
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

  if (webauthnForm) webauthnForm.addEventListener("submit", async function (event) {
    event.preventDefault();
    if (!supportsWebauthn()) {
      S.toast(S.t("users.hardware_unsupported"), "error");
      return;
    }
    const usage = (webauthnUsage && webauthnUsage.value) || "second_factor";
    const body = { usage: usage };
    if (me && me.auth_mode !== "passwordless") {
      body.password = webauthnPassword ? webauthnPassword.value : "";
    }
    if (me && me.totp_enabled && webauthnTotp && webauthnTotp.value.trim()) {
      body.totp = webauthnTotp.value.trim();
    }
    if (webauthnAdd) webauthnAdd.disabled = true;
    try {
      const started = await S.api("/api/auth/webauthn/register/begin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const publicKey = (started.options && started.options.publicKey) || {};
      const credential = await navigator.credentials.create({ publicKey: creationOptions(publicKey) });
      const result = await S.jsonPost("/api/auth/webauthn/register/finish", {
        challenge_id: started.challenge_id,
        credential: publicKeyToJson(credential),
        label: (webauthnLabel && webauthnLabel.value.trim()) || "",
      });
      const saved = (result && result.credential) || {};
      if (saved.converted) {
        S.toast(S.t("users.hardware_converted"), "ok");
      } else {
        S.toast(S.t("users.hardware_added"), "ok");
      }
      if (webauthnPassword) webauthnPassword.value = "";
      if (webauthnTotp) webauthnTotp.value = "";
      if (webauthnLabel) webauthnLabel.value = "";
      await loadMe();
    } catch (error) {
      const message = error && error.name === "NotAllowedError"
        ? S.t("users.hardware_cancelled")
        : (error && error.message) || S.t("users.hardware_cancelled");
      S.toast(message, "error");
    } finally {
      if (webauthnAdd) webauthnAdd.disabled = !supportsWebauthn();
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

  // -- Anmelde-Verlauf -------------------------------------------------------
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
      passkey: S.t("users.method_passkey"),
      device: S.t("users.method_device"),
      "admin-password-reset": S.t("users.method_admin_password_reset"),
      "admin-totp-reset": S.t("users.method_admin_totp_reset"),
      "admin-webauthn-reset": S.t("users.method_admin_webauthn_reset"),
      "admin-passwordless-disable": S.t("users.method_admin_webauthn_reset"),
    };
    return labels[method] || method || "–";
  }

  function renderLoginEvents(events) {
    loginEvents = events || [];
    loginPage = 0;
    renderLoginPage();
  }

  const LOGINS_PER_PAGE = 10;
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

  // -- Benutzerverwaltung (Admin) -------------------------------------------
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
      const passwordless = user.auth_mode === "passwordless";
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
        !passwordless && user.totp_enabled ? S.el("button", {
          class: "button ghost", type: "button", text: S.t("users.reset_2fa"),
          onclick: function () { resetTotp(user); },
        }) : null,
        passwordless ? S.el("button", {
          class: "button ghost", type: "button", text: S.t("users.admin_passwordless_disable"),
          onclick: function () { disablePasswordless(user); },
        }) : null,
        !passwordless && user.webauthn_count ? S.el("button", {
          class: "button ghost", type: "button", text: S.t("users.reset_hardware"),
          onclick: function () { resetHardware(user); },
        }) : null,
        S.el("button", {
          class: "button", type: "button", text: S.t("users.activity_button"),
          disabled: isSelf ? "disabled" : null,
          onclick: function () { openActivityModal(user); },
        }),
        S.el("button", {
          class: "button danger", type: "button", text: S.t("common.delete"),
          disabled: isSelf ? "disabled" : null,
          onclick: function () { removeUser(user); },
        })
      );
      const twoFactor = S.el("td", {},
        passwordless ? S.el("span", {
          class: "badge badge-ok", title: S.t("users.passwordless_active"),
          text: "🔑 " + S.t("users.passwordless_disable"),
        }) : S.el("span", {
          class: user.totp_enabled ? "badge badge-ok" : "badge",
          text: user.totp_enabled ? S.t("users.totp_on") : S.t("users.totp_off"),
        })
      );
      if (!passwordless && user.webauthn_count) {
        twoFactor.appendChild(S.el("span", {
          class: "badge badge-ok", style: "margin-left:6px",
          text: "🔑 " + user.webauthn_count,
          title: S.t("users.hardware"),
        }));
      }
      body.appendChild(S.el("tr", {},
        S.el("td", {}, S.el("strong", { text: user.username }),
          isSelf ? S.el("span", { class: "muted", text: S.t("users.you") }) : null),
        S.el("td", {}, roleSelect),
        S.el("td", {}, S.el("span", {
          class: user.is_active ? "badge badge-ok" : "badge badge-error",
          text: user.is_active ? S.t("users.active") : S.t("users.inactive"),
        })),
        twoFactor,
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

  async function disablePasswordless(user) {
    if (!window.confirm(
      S.t("users.confirm_passwordless_disable").replace("{username}", user.username) + " " + S.t("users.passwordless_disable_extra")
    )) return;
    const password = window.prompt(
      S.t("users.new_password_prompt").replace("{username}", user.username)
    );
    if (!password) return;
    const reason = window.prompt(S.t("users.passwordless_disable_reason"), S.t("users.device_lost"));
    if (reason === null) return;
    const keep = window.confirm(S.t("users.passwordless_keep_keys"));
    try {
      await S.api("/api/users/" + user.id + "/passwordless/disable", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-Smemo-Reason": (reason.trim() || "Passwortlos deaktiviert"),
        },
        body: JSON.stringify({ new_password: password, keep_as_second_factor: keep }),
      });
      S.toast(S.t("users.passwordless_disabled"), "ok");
      await loadUsers();
    } catch (error) {
      S.toast(error.message, "error");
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

  // -- Kontoreset mit Aktivitätsprüfung (Admin) ------------------------------
  const activityModal = document.getElementById("activity-modal");
  const activityList = document.getElementById("activity-list");
  const activityUser = document.getElementById("activity-user");
  const activityWindowLine = document.getElementById("activity-window");
  const activityQuestions = document.getElementById("activity-questions");
  const activityReason = document.getElementById("activity-reason");
  const activityNewPassword = document.getElementById("activity-new-password");
  const activityIdentityCheck = document.getElementById("activity-identity-check");
  const activityResetButton = document.getElementById("activity-reset");
  let activityTarget = null;
  let activityEntries = [];
  let activityLoaded = false;
  const ACTIVITY_PER_PAGE = 10;
  let activityPage = 0;

  function kindLabel(kind) {
    const key = "users.activity_kind_" + kind;
    const label = S.t(key);
    return label && label !== key ? label : (kind || "–");
  }

  function stateText(value) {
    // Zustands-Kennungen (z. B. „users.state_2fa_on“) werden übersetzt;
    // freie Werte (Titel, Bezeichnungen) bleiben unverändert.
    if (value === undefined || value === null || value === "") return "";
    const key = String(value);
    return S.t(key, key) || key;
  }

  function activityDetail(entry) {
    const parts = [];
    if (entry.before !== undefined || entry.after !== undefined) {
      const before = stateText(entry.before) || S.t("users.activity_no_before");
      const after = stateText(entry.after) || S.t("users.activity_no_before");
      parts.push(S.t("users.activity_before_after")
        .replace("{before}", before).replace("{after}", after));
    }
    if (entry.name) parts.push(entry.name);
    if (entry.usage) {
      parts.push(entry.usage === "passwordless"
        ? S.t("users.activity_usage_passkey")
        : S.t("users.activity_usage_2fa"));
    }
    if (entry.source === "login") {
      parts.push((entry.success ? S.t("users.success") : S.t("users.failed"))
        + (entry.method ? " · " + entry.method : ""));
    }
    return parts.join(" · ");
  }

  function renderActivity() {
    activityList.replaceChildren();
    if (!activityEntries.length) {
      activityList.appendChild(S.el("p", { class: "muted", text: S.t("users.activity_empty") }));
      return;
    }
    const ordered = activityEntries.slice().reverse();
    const pages = Math.max(1, Math.ceil(ordered.length / ACTIVITY_PER_PAGE));
    activityPage = Math.min(Math.max(0, activityPage), pages - 1);
    const slice = ordered.slice(
      activityPage * ACTIVITY_PER_PAGE,
      activityPage * ACTIVITY_PER_PAGE + ACTIVITY_PER_PAGE
    );

    const table = S.el("table");
    table.appendChild(S.el("thead", {}, S.el("tr", {},
      S.el("th", { text: S.t("users.activity_col_time") }),
      S.el("th", { text: S.t("users.activity_col_kind") }),
      S.el("th", { text: S.t("users.activity_col_client") })
    )));
    const body = S.el("tbody");
    slice.forEach(function (entry) {
      const detail = activityDetail(entry);
      body.appendChild(S.el("tr", {},
        S.el("td", { text: formatTime(entry.at) }),
        S.el("td", {},
          S.el("span", { text: kindLabel(entry.kind) }),
          detail ? S.el("div", { class: "muted", text: detail }) : null),
        S.el("td", { class: "muted", text: (entry.client || "–") + " · " + (entry.ip || "–") })
      ));
    });
    table.appendChild(body);
    activityList.appendChild(table);

    if (pages > 1) {
      activityList.appendChild(S.el("div", { class: "pager" },
        S.el("button", {
          type: "button", class: "button ghost", text: S.t("common.back"),
          disabled: activityPage === 0 ? "disabled" : null,
          onclick: function () { if (activityPage > 0) { activityPage -= 1; renderActivity(); } },
        }),
        S.el("span", { class: "muted", text: S.t("users.page").replace("{page}", activityPage + 1).replace("{pages}", pages) }),
        S.el("button", {
          type: "button", class: "button ghost", text: S.t("common.next"),
          disabled: activityPage >= pages - 1 ? "disabled" : null,
          onclick: function () { if (activityPage < pages - 1) { activityPage += 1; renderActivity(); } },
        })
      ));
    }
  }

  function buildQuestions() {
    activityQuestions.replaceChildren();
    const chosen = [];
    const used = {};
    activityEntries.slice().reverse().forEach(function (entry) {
      if (chosen.length >= 3) return;
      let question = "";
      if (entry.kind === "rename" && entry.after) {
        question = S.t("users.activity_q_rename").replace("{after}", entry.after);
      } else if (entry.kind === "move") {
        question = S.t("users.activity_q_move");
      } else if (entry.kind === "upload") {
        question = S.t("users.activity_q_upload");
      } else if (entry.kind === "tag_add" && entry.name) {
        question = S.t("users.activity_q_tag");
      } else if (entry.kind === "folder_create" && entry.name) {
        question = S.t("users.activity_q_folder");
      }
      if (!question || used[entry.kind]) return;
      used[entry.kind] = true;
      chosen.push(question);
    });
    if (chosen.length < 2) {
      activityEntries.slice(-3).reverse().forEach(function (entry) {
        if (chosen.length >= 3) return;
        chosen.push(S.t("users.activity_q_generic")
          .replace("{at}", formatTime(entry.at))
          .replace("{kind}", kindLabel(entry.kind)));
      });
    }
    chosen.forEach(function (question) {
      activityQuestions.appendChild(S.el("div", { class: "activity-question" },
        S.el("input", {
          type: "text", class: "activity-question-input", maxlength: "500",
          value: question, title: S.t("users.activity_questions_hint"),
          "aria-label": S.t("users.activity_question_label"),
          oninput: updateActivityResetState,
        }),
        S.el("input", {
          type: "text", class: "activity-answer-input", maxlength: "500",
          placeholder: S.t("users.activity_answer_placeholder"),
          "aria-label": S.t("users.activity_answer_placeholder"),
          oninput: updateActivityResetState,
        })
      ));
    });
  }

  function updateActivityResetState() {
    if (!activityResetButton) return;
    const ready = activityLoaded
      && activityIdentityCheck && activityIdentityCheck.checked
      && activityNewPassword && activityNewPassword.value.trim().length >= 10
      && activityReason && activityReason.value.trim().length >= 3;
    activityResetButton.disabled = !ready;
  }

  function closeActivityModal() {
    if (activityModal) activityModal.classList.add("hidden");
    activityTarget = null;
    activityEntries = [];
    activityLoaded = false;
    activityPage = 0;
  }

  async function openActivityModal(user) {
    activityTarget = user;
    activityEntries = [];
    activityLoaded = false;
    activityPage = 0;
    if (activityUser) activityUser.textContent = user.username || "";
    if (activityWindowLine) activityWindowLine.textContent = "";
    if (activityQuestions) activityQuestions.replaceChildren();
    if (activityReason) activityReason.value = "";
    if (activityNewPassword) activityNewPassword.value = "";
    if (activityIdentityCheck) activityIdentityCheck.checked = false;
    if (activityList) activityList.replaceChildren(
      S.el("p", { class: "muted", text: S.t("users.activity_loading") }));
    if (activityModal) activityModal.classList.remove("hidden");
    updateActivityResetState();
    try {
      const data = await S.api("/api/users/" + encodeURIComponent(user.id) + "/activity?limit=30", {
        headers: { "X-Smemo-Reason": "Aktivitätsprüfung (Kontoreset)" },
      });
      activityEntries = (data && data.activity) || [];
      if (activityWindowLine) {
        activityWindowLine.textContent = S.t("users.activity_window")
          .replace("{days}", (data && data.window_days) || 90);
      }
      activityLoaded = true;
      renderActivity();
      buildQuestions();
    } catch (error) {
      if (activityList) activityList.replaceChildren(
        S.el("p", { class: "error-line",
          text: S.t("users.activity_load_failed").replace("{error}", error.message) }));
    }
    updateActivityResetState();
  }

  async function submitActivityReset() {
    const user = activityTarget;
    if (!user) return;
    if (!window.confirm(
      S.t("users.activity_reset_confirm").replace("{username}", user.username || "")
    )) return;
    const answers = [];
    activityQuestions.querySelectorAll(".activity-question").forEach(function (row) {
      const questionInput = row.querySelector(".activity-question-input");
      const answerInput = row.querySelector(".activity-answer-input");
      answers.push({
        id: "",
        question: questionInput ? questionInput.value.trim() : "",
        answer: answerInput ? answerInput.value.trim() : "",
      });
    });
    const reason = activityReason.value.trim();
    activityResetButton.disabled = true;
    try {
      await S.api("/api/users/" + encodeURIComponent(user.id) + "/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-Smemo-Reason": reason },
        body: JSON.stringify({
          new_password: activityNewPassword.value,
          reason: reason,
          answers: answers,
        }),
      });
      S.toast(S.t("users.activity_reset_done"), "ok");
      closeActivityModal();
      await loadUsers();
    } catch (error) {
      S.toast(S.t("users.activity_reset_failed").replace("{error}", error.message), "error");
      updateActivityResetState();
    }
  }

  if (activityReason) activityReason.addEventListener("input", updateActivityResetState);
  if (activityNewPassword) activityNewPassword.addEventListener("input", updateActivityResetState);
  if (activityIdentityCheck) activityIdentityCheck.addEventListener("change", updateActivityResetState);
  if (activityResetButton) activityResetButton.addEventListener("click", submitActivityReset);
  const activityCloseButton = document.getElementById("activity-modal-close");
  const activityCancelButton = document.getElementById("activity-cancel");
  if (activityCloseButton) activityCloseButton.addEventListener("click", closeActivityModal);
  if (activityCancelButton) activityCancelButton.addEventListener("click", closeActivityModal);

  loadMe();
})();
