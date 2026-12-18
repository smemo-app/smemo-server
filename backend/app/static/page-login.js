/* Anmeldung mit Benutzername und Passwort (optional 2FA). */
(function () {
  "use strict";
  const S = window.Smemo;
  const form = document.getElementById("login-form");
  const errorLine = document.getElementById("login-error");
  const hint = document.getElementById("login-hint");
  const totpField = document.getElementById("totp-field");
  const totpInput = document.getElementById("totp-input");

  const params = new URLSearchParams(window.location.search);
  // Nach erfolgreicher Anmeldung niemals zurück auf /login (sonst wirkt der
  // Login wie eine Endlosschleife, z. B. nach einem 401-Redirect).
  function safeNext(value) {
    const candidate = String(value || "").trim();
    if (!candidate || candidate.charAt(0) !== "/" || candidate.startsWith("//")) {
      return "/";
    }
    if (candidate === "/login" || candidate.startsWith("/login?")) return "/";
    return candidate;
  }
  const next = safeNext(params.get("next") || "/");
  const submitButton = form.querySelector('button[type="submit"]');
  const GENERIC_LOGIN_ERROR = S.t("login.generic_failed");

  function friendlyError(message) {
    const text = String(message || "").trim();
    if (!text) return GENERIC_LOGIN_ERROR;
    if (text.indexOf("2FA-Code erforderlich") !== -1) {
      return S.t("login.totp_required");
    }
    if (text.indexOf("Serverfehler") !== -1) return text;
    if (text.indexOf("Fehlversuche") !== -1) return text;
    return GENERIC_LOGIN_ERROR;
  }

  function showError(message) {
    errorLine.textContent = message;
    errorLine.classList.remove("hidden");
  }

  function showLoginError(message) {
    showError(friendlyError(message));
    // 2FA-Feld erst nach dem Hinweis anzeigen (das Passwort war dann korrekt).
    if (totpField && String(message || "").indexOf("2FA") !== -1) {
      totpField.classList.remove("hidden");
      if (totpInput) totpInput.focus();
    }
  }

  function clearError() {
    errorLine.classList.add("hidden");
    errorLine.textContent = "";
  }

  async function configure() {
    try {
      await S.api("/api/auth/status");
      hint.textContent = S.t("login.hint");
    } catch (error) {
      hint.textContent = S.t("login.status_failed") + ": " + error.message;
    }
  }

  form.addEventListener("submit", async function (event) {
    event.preventDefault();
    const username = document.getElementById("username-input").value.trim();
    const password = document.getElementById("password-input").value;
    if (!username || !password) {
      showError(S.t("login.required"));
      return;
    }
    clearError();
    if (submitButton) {
      submitButton.disabled = true;
      submitButton.dataset.label = submitButton.textContent;
      submitButton.textContent = S.t("login.submitting");
    }
    try {
      const totp = totpInput ? totpInput.value.trim() : "";
      const payload = { username: username, password: password };
      if (totp) payload.totp = totp;
      const response = await S.api("/api/auth/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (response && response.user && response.user.must_change_password) {
        window.location.href = "/users";
        return;
      }
      window.location.href = next;
    } catch (error) {
      showLoginError(error.message);
    } finally {
      if (submitButton) {
        submitButton.disabled = false;
        submitButton.textContent = submitButton.dataset.label || S.t("login.submit");
      }
    }
  });

  configure();
})();
